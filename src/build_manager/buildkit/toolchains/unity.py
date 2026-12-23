# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A Unity editor and its platform modules at an exact version, shared by every project.

A project that rebuilds a Unity player needs the editor of the exact version and changeset the
player was built with, plus the platform modules (such as iOS Build Support) it targets. This
fetches them from Unity's public release API, with no Unity account and nothing installed
system-wide: the macOS packages are expanded with ``pkgutil`` into::

    <shared tools>/unity/<version>-<changeset>/
        toolchain.json          what was fetched and verified, per module
        Unity.app/              the editor (il2cpp, the .NET runtime, class libraries)
        PlaybackEngines/<Module folder>/

A later request for another module adds it beside the editor without fetching the editor
again. A lock keeps two projects from fetching the same version at once. Versions stay until
``remove`` deletes one: other projects may use them.

    python -m build_manager.buildkit.toolchains.unity ensure VERSION CHANGESET [--module ios ...]
    python -m build_manager.buildkit.toolchains.unity list
    python -m build_manager.buildkit.toolchains.unity remove VERSION CHANGESET

``ensure`` prints ``{"path": ...}`` on its last line. It downloads several gigabytes the first
time; run it as a project step, not at import.
"""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

from . import shared_directory

RELEASE_API = 'https://services.api.unity.com/unity/editor/release/v1/releases'
SCHEMA = 1
RECORD = 'toolchain.json'
VERSION = re.compile(r'\d+\.\d+\.\d+[abfp]\d+')
CHANGESET = re.compile(r'[0-9a-f]{12}')
# The folder each module's package installs under PlaybackEngines/.
MODULE_FOLDERS = {'ios': 'iOSSupport', 'appletv': 'AppleTVSupport', 'visionos': 'VisionOSPlayer',
                  'android': 'AndroidPlayer', 'webgl': 'WebGLSupport', 'mac-il2cpp': 'MacStandaloneSupport'}


def key(version, changeset):
    if not VERSION.fullmatch(str(version)) or not CHANGESET.fullmatch(str(changeset)):
        raise ValueError('A Unity version looks like 6000.3.28f1 and its changeset is 12 hexadecimal characters.')
    return f'{version}-{changeset}'


def root():
    return shared_directory() / 'unity'


def directory(version, changeset):
    return root() / key(version, changeset)


def _record(path):
    try:
        data = json.loads((path / RECORD).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get('schema') == SCHEMA else {}


def ready(version, changeset, modules=()):
    """Whether the editor and every module in ``modules`` are installed and recorded."""
    path = directory(version, changeset)
    record = _record(path)
    if (record.get('version'), record.get('changeset')) != (version, changeset):
        return False
    if not (path / 'Unity.app' / 'Contents').is_dir():
        return False
    return all(name in record.get('modules', {}) and (path / 'PlaybackEngines' / MODULE_FOLDERS[name]).is_dir()
               for name in modules)


def _package(name, item):
    integrity = item.get('integrity', '')
    md5 = integrity.split('-', 1)[1] if integrity.startswith('md5-') else ''
    return dict(name=name, url=item['url'], size=int(item['downloadSize']['value']), md5=md5)


def release_packages(version, changeset, modules, *, architecture='ARM64', opener=urllib.request.urlopen):
    """``{'editor': package, <module>: package}`` from the release API, for macOS packages."""
    query = urllib.parse.urlencode({'version': version, 'architecture': architecture, 'platform': 'MAC_OS'})
    with opener(f'{RELEASE_API}?{query}', timeout=60) as response:
        data = json.load(response)
    for release in data.get('results', []):
        if release.get('version') != version:
            continue
        if not str(release.get('shortRevision', '')).startswith(changeset[:12]):
            raise ValueError(f'Unity {version} is changeset {release.get("shortRevision")}, not {changeset}.')
        for download in release.get('downloads', []):
            if download.get('type') != 'PKG':
                continue
            found = {'editor': _package('editor', download)}
            offered = {row.get('id'): row for row in download.get('modules', [])}
            missing = [name for name in modules if name not in offered]
            if missing:
                raise ValueError(f'Unity {version} offers no module ' + ', '.join(missing) + '.')
            found.update((name, _package(name, offered[name])) for name in modules)
            return found
    raise ValueError(f'The Unity release API lists no macOS {architecture} packages for {version}.')


def _md5(path):
    digest = hashlib.md5()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(8 << 20), b''):
            digest.update(block)
    return base64.b64encode(digest.digest()).decode()


def download(package, folder, log=print):
    """Fetch one package into ``folder``, resuming a partial download; checks size and MD5."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / Path(urllib.parse.urlparse(package['url']).path).name
    if target.exists() and target.stat().st_size == package['size'] and (
            not package['md5'] or _md5(target) == package['md5']):
        log(f'{target.name}: already downloaded and verified')
        return target
    partial = target.with_name(target.name + '.part')
    log(f'{target.name}: downloading {package["size"] / 1e9:.2f} GB')
    subprocess.run(['curl', '--fail', '--location', '--retry', '5', '--retry-delay', '5', '-C', '-',
                    '--output', str(partial), package['url']], check=True)
    if partial.stat().st_size != package['size']:
        raise ValueError(f'{target.name}: {partial.stat().st_size} bytes, expected {package["size"]}.')
    if package['md5'] and _md5(partial) != package['md5']:
        partial.unlink()
        raise ValueError(f'{target.name}: checksum mismatch; the download was removed.')
    partial.rename(target)
    return target


def _payload(expanded, wanted):
    for candidate in sorted(expanded.rglob(wanted)):
        if candidate.is_dir():
            return candidate
    raise ValueError(f'The expanded package has no {wanted}.')


def _expand(package, scratch, wanted, name):
    subprocess.run(['pkgutil', '--expand-full', str(package), str(scratch / name)], check=True)
    return _payload(scratch / name, wanted)


@contextmanager
def _locked(path):
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def ensure(version, changeset, modules=('ios',), *, keep_downloads=False, log=print,
           opener=urllib.request.urlopen):
    """The folder holding the editor and ``modules`` at this exact version, fetched if needed."""
    modules = tuple(dict.fromkeys(modules))
    unknown = [name for name in modules if name not in MODULE_FOLDERS]
    if unknown:
        raise ValueError('Unknown Unity module ' + ', '.join(unknown) + '; choose from ' +
                         ', '.join(MODULE_FOLDERS) + '.')
    path = directory(version, changeset)
    if ready(version, changeset, modules):
        return path
    if sys.platform != 'darwin':
        raise ValueError('The Unity toolchain is fetched as macOS packages; run this on a Mac.')
    with _locked(root() / f'.{key(version, changeset)}.lock'):
        if ready(version, changeset, modules):  # another project fetched it meanwhile
            return path
        path.mkdir(parents=True, exist_ok=True)
        record = _record(path) or dict(schema=SCHEMA, version=version, changeset=changeset, modules={})
        editor = (path / 'Unity.app' / 'Contents').is_dir() and 'editor' in record
        wanted = [name for name in modules if not ready(version, changeset, (name,))]
        packages = release_packages(version, changeset, wanted, opener=opener)
        downloads = path / 'downloads'
        with tempfile.TemporaryDirectory(dir=path, prefix='.unpack-') as scratch:
            scratch = Path(scratch)
            if not editor:
                log('expanding the editor package')
                app = _expand(download(packages['editor'], downloads, log), scratch, 'Unity.app', 'editor')
                shutil.rmtree(path / 'Unity.app', ignore_errors=True)
                shutil.move(str(app), path / 'Unity.app')
                record['editor'] = packages['editor']
            for name in wanted:
                folder = MODULE_FOLDERS[name]
                log(f'expanding the {name} module')
                found = _expand(download(packages[name], downloads, log), scratch, folder, name)
                (path / 'PlaybackEngines').mkdir(exist_ok=True)
                shutil.rmtree(path / 'PlaybackEngines' / folder, ignore_errors=True)
                shutil.move(str(found), path / 'PlaybackEngines' / folder)
                record['modules'][name] = packages[name]
                (path / RECORD).write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
        (path / RECORD).write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
        if not keep_downloads:
            shutil.rmtree(downloads, ignore_errors=True)
    log(f'Unity {version} ready in {path}')
    return path


def installed():
    """``[{version, changeset, modules, path}]`` for every recorded version."""
    rows = []
    if root().is_dir():
        for path in sorted(root().iterdir()):
            record = _record(path)
            if record:
                rows.append(dict(version=record['version'], changeset=record['changeset'],
                                 modules=sorted(record.get('modules', {})), path=str(path)))
    return rows


def remove(version, changeset):
    """Delete one version; True when it was there. Other projects may still need it."""
    path = directory(version, changeset)
    with _locked(root() / f'.{key(version, changeset)}.lock'):
        if not path.exists():
            return False
        shutil.rmtree(path)
        return True


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m build_manager.buildkit.toolchains.unity')
    sub = parser.add_subparsers(dest='command', required=True)
    fetch = sub.add_parser('ensure', help='Fetch the editor and modules at this version unless present')
    for command in (fetch, sub.add_parser('remove', help='Delete one version from the shared folder')):
        command.add_argument('version')
        command.add_argument('changeset')
    fetch.add_argument('--module', action='append', dest='modules', help='A platform module, such as ios')
    fetch.add_argument('--keep-downloads', action='store_true')
    sub.add_parser('list', help='The versions in the shared folder')
    args = parser.parse_args(argv)
    log = lambda text: print(text, file=sys.stderr, flush=True)  # noqa: E731
    try:
        if args.command == 'ensure':
            result = dict(path=str(ensure(args.version, args.changeset, args.modules or ('ios',),
                                          keep_downloads=args.keep_downloads, log=log)))
        elif args.command == 'remove':
            result = dict(removed=remove(args.version, args.changeset))
        else:
            result = dict(installed=installed())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'Unity toolchain: {error}', file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
