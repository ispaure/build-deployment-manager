# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Package an .app folder as a ZIP that installs and unpacks cleanly.

``zip_app`` always drops resource forks, extended attributes and quarantine flags. Without
``--norsrc --noextattr`` ditto writes AppleDouble ``._`` sidecars and ``__MACOSX/`` entries,
which break unpacking on a device and change the archive between identical builds. It keeps
the .app folder as the archive's top level, replaces an older archive, and refuses an archive
that holds sidecars anyway.

    python -m build_manager.buildkit.packaging zip-app APP ARCHIVE [--store]
    python -m build_manager.buildkit.packaging zip-app --find-in FOLDER ARCHIVE

Each prints one JSON line: the archive, its size, SHA-256 and entry count.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile

DITTO = '/usr/bin/ditto'
# Never write resource forks, extended attributes or quarantine flags into an app archive.
CLEAN_FLAGS = ('--norsrc', '--noextattr', '--noqtn')


def single_app(folder):
    """The one .app directly inside ``folder``; ValueError when there are none or several."""
    folder = Path(folder)
    apps = sorted(path for path in folder.glob('*.app') if path.is_dir())
    if len(apps) != 1:
        found = ', '.join(path.name for path in apps) or 'none'
        raise ValueError(f'Expected exactly one .app in {folder}; found {found}.')
    return apps[0]


def sidecars(archive):
    """Archive entries that are AppleDouble sidecars or macOS metadata folders."""
    with zipfile.ZipFile(archive) as opened:
        return [name for name in opened.namelist()
                if name.startswith('__MACOSX/') or Path(name).name.startswith('._')]


def digest(path):
    hashed = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            hashed.update(block)
    return hashed.hexdigest()


def zip_app(app, archive, *, store=False, run=subprocess.run):
    """Write ``app`` (an .app folder) to ``archive`` with the .app as its top level; return its facts.

    ``store`` writes entries uncompressed (deflate level 0), for apps whose data is already compressed or that
    are unpacked often. An older ``archive`` is replaced.
    """
    app, archive = Path(app), Path(archive)
    if app.suffix != '.app' or not app.is_dir():
        raise ValueError(f'Expected an .app folder; got {app}.')
    if not (app / 'Info.plist').is_file() and not (app / 'Contents' / 'Info.plist').is_file():
        raise ValueError(f'{app} has no Info.plist, so it is not a built app.')
    if not Path(DITTO).is_file():
        raise RuntimeError('Packaging an app needs ditto, which ships with macOS.')
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.unlink(missing_ok=True)
    argv = [DITTO, '-c', '-k', *CLEAN_FLAGS, '--keepParent']
    if store:
        argv += ['--zlibCompressionLevel', '0']
    run([*argv, str(app), str(archive)], check=True)
    unwanted = sidecars(archive)
    if unwanted:
        archive.unlink()
        raise RuntimeError(f'{archive.name} would hold {len(unwanted)} AppleDouble sidecars, such as '
                           f'{unwanted[0]}; it was removed.')
    with zipfile.ZipFile(archive) as opened:
        entries = len(opened.namelist())
    return dict(archive=str(archive), bytes=archive.stat().st_size, sha256=digest(archive), entries=entries,
                app=app.name, stored=store)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m build_manager.buildkit.packaging',
                                     description='Package built apps.')
    commands = parser.add_subparsers(dest='command', required=True)
    zipping = commands.add_parser('zip-app', help='Write an .app folder to a clean ZIP')
    zipping.add_argument('app', nargs='?', help='The .app folder')
    zipping.add_argument('archive', help='The ZIP to write; an older one is replaced')
    zipping.add_argument('--find-in', metavar='FOLDER', help='Use the one .app in FOLDER instead of naming it')
    zipping.add_argument('--store', action='store_true', help='Write entries uncompressed')
    args = parser.parse_args(argv)
    if (args.app is None) == (args.find_in is None):
        parser.error('Name the app, or give --find-in, but not both.')
    try:
        app = single_app(args.find_in) if args.find_in else args.app
        result = zip_app(app, args.archive, store=args.store)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(json.dumps(dict(status='failed', error=str(error))), flush=True)
        return 1
    print(json.dumps(dict(result, status='passed')), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
