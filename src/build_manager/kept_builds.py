# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The newest installable build of each app, kept in the Manager's own cache.

Storage cleanup removes the packages saved runs hold. Sending an app to one more device
should not need a rebuild because of that, so a finished run's device packages are copied
here, one per app and variant; a newer build replaces the older. On an APFS disk the copy
shares its storage with the original until that is cleaned up.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

OVERRIDE = 'BUILD_MANAGER_LATEST_BUILDS'  # another folder, or "off" to keep nothing (the contract suite)
META = 'build.json'


def folder():
    """Where the builds are kept, or None when that is off."""
    override = os.environ.get(OVERRIDE, '').strip()
    if override:
        return None if override == 'off' else Path(override)
    from .registry import cache_directory
    return cache_directory() / 'latest-builds'


def _entry(root, project, package):
    identity = [project, package['app'], package['platform'], package['step'], package['name']]
    return root / hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]


def _meta(entry):
    try:
        value = json.loads((entry / META).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _copy(source, target):
    if sys.platform == 'darwin' and subprocess.run(['/bin/cp', '-c', str(source), str(target)],
                                                   capture_output=True, timeout=600).returncode == 0:
        return
    shutil.copyfile(source, target)


def keep(result_path):
    """Keep a finished run's device packages; returns the names kept. Runs whose checks failed keep nothing."""
    from .device_inventory import run_packages
    from .latest_install import device_packages
    root = folder()
    if root is None:
        return []
    passed = {package['sha256'] for package in run_packages(result_path)}
    try:
        project = json.loads((Path(result_path).parent / 'plan.json').read_text(encoding='utf-8')).get('project', '')
    except (OSError, ValueError):
        return []
    kept = []
    for package in device_packages(result_path):
        entry = _entry(root, project, package)
        known = _meta(entry)
        if package['sha256'] not in passed or known.get('built_at', '') >= package['built_at']:
            continue
        entry.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = package['sha256'] + Path(package['name']).suffix
        partial = entry / (uuid4().hex + '.partial')
        try:
            _copy(package['file'], partial)
            os.replace(partial, entry / name)
        finally:
            partial.unlink(missing_ok=True)
        meta = entry / (uuid4().hex + '.partial')
        meta.write_text(json.dumps(dict(schema=1, project=project, file=name, **{key: package[key] for key in (
            'app', 'title', 'platform', 'version', 'build', 'name', 'step', 'sha256', 'built_at', 'run')})), encoding='utf-8')
        os.replace(meta, entry / META)
        if known.get('file') and known['file'] != name and Path(known['file']).name == known['file']:
            (entry / known['file']).unlink(missing_ok=True)
        kept.append(package['name'])
    return kept


def find(sha256):
    """The kept copy of a package, or None."""
    root = folder()
    if root is None or not sha256 or not root.is_dir():
        return None
    return next((path for path in root.glob('*/' + sha256 + '.*') if path.is_file()), None)
