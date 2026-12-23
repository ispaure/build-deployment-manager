# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Superseded app copies that CoreDevice keeps for binary delta installs.

Every ``devicectl device install app`` stashes a full copy of the installed app
in CoreDevice's own container, one per build and device:

    AppInstallationBinaryDeltas/<bundle id>/<build hash>/<device id>/<bundle id>/Stashed/<App>.app

A later install of the same app to the same device sends only the difference
from that copy, so only the newest copy per app and device can still serve as
a base: the device no longer runs any older build. CoreDevice never removes the
older copies, and a few weeks of device installs left hundreds of gigabytes.
This keeps the newest copy of each app on each device and removes the others
once they have been idle for 15 minutes, and nothing at all while a devicectl
process runs or the process list cannot be read. Removing a copy costs at most
one full install instead of a delta.

macOS keeps other apps' containers private: a process without Full Disk Access
cannot read this folder. The result then says so instead of failing. Headless
and standard library only, since device steps may run it after an install.
"""
from pathlib import Path
import os
import re
import shutil
import stat
import subprocess
import sys
import time

IDLE_SECONDS = 15 * 60
TOOLS = ('devicectl',)
_DEVICE = re.compile(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')
_BUILD = re.compile(r'[0-9a-f]{64}')
BLOCKED = ('macOS blocks access to CoreDevice\'s install copies. Give the app that runs '
           'the Manager Full Disk Access in System Settings, Privacy & Security, to clean them.')


def default_root():
    if sys.platform != 'darwin':
        return None
    return (Path.home() / 'Library/Containers/com.apple.CoreDevice.CoreDeviceService/Data/Library/Caches'
            / 'AppInstallationBinaryDeltas')


def access_problem(root=None):
    """BLOCKED when macOS keeps this process out of CoreDevice's copies, else ''.

    A Mac that never installed on a device has no folder, which is no problem.
    """
    root = default_root() if root is None else Path(root)
    if root is None:
        return ''
    try:
        next(iter(root.iterdir()), None)
    except PermissionError:
        return BLOCKED
    except OSError:
        return ''
    return ''


def installing():
    """True when a devicectl process runs or its absence cannot be established."""
    for name in TOOLS:
        try:
            found = subprocess.run(['/usr/bin/pgrep', '-x', '-U', str(os.getuid()), name],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return True
        if found.returncode != 1:
            return True
    return False


def _directory(path):
    """lstat of a plain directory owned by this user, else None."""
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return None
    return info


def _allocated(path):
    total = 0
    for folder, folders, files in os.walk(path):
        for name in folders + files:
            try:
                info = os.lstat(os.path.join(folder, name))
            except OSError:
                continue
            if not stat.S_ISDIR(info.st_mode):
                total += getattr(info, 'st_blocks', 0) * 512
    return total


def _copies(root, bundles, cancelled):
    """{(bundle, device): [(mtime, device folder)]} for every stashed copy."""
    found = {}
    for bundle in sorted(root.iterdir()):
        if cancelled():
            break
        if bundles is not None and bundle.name not in bundles or not _directory(bundle):
            continue
        for build in sorted(bundle.iterdir()):
            if not _BUILD.fullmatch(build.name) or not _directory(build):
                continue
            for device in sorted(build.iterdir()):
                info = _directory(device) if _DEVICE.fullmatch(device.name) else None
                if info is not None:
                    found.setdefault((bundle.name, device.name), []).append((info.st_mtime, device))
    return found


def superseded(*, root=None, bundles=None, now=None, idle=IDLE_SECONDS, is_installing=None,
               cancelled=lambda: False):
    """(rows, blocked): every copy but the newest per app and device, idle long enough to remove.

    blocked explains why nothing could be read: macOS privacy or a running install.
    """
    root = default_root() if root is None else Path(root)
    if root is None or not root.exists():
        return [], ''
    if (is_installing or installing)():
        return [], 'A device install is running.'
    now = time.time() if now is None else now
    try:
        if root.is_symlink() or not root.is_dir():
            return [], ''
        copies = _copies(root, None if bundles is None else set(bundles), cancelled)
    except PermissionError:
        return [], BLOCKED
    except OSError as error:
        return [], str(error)
    rows = []
    for (bundle, device), entries in sorted(copies.items()):
        entries.sort(key=lambda entry: (entry[0], str(entry[1])), reverse=True)
        for mtime, path in entries[1:]:
            if now - mtime >= idle:
                rows.append(dict(path=str(path), bundle=bundle, device=device, allocated_bytes=None))
    return rows, ''


def remove(rows, *, root=None, now=None, idle=IDLE_SECONDS, is_installing=None, cancelled=lambda: False):
    """Remove reviewed copies after rechecking that no install started and each is still superseded."""
    removed, skipped, regained = [], [], 0
    if rows and (is_installing or installing)():
        return dict(removed=removed, skipped=[f"{row['path']}: A device install is running." for row in rows],
                    regained=0)
    current, blocked = superseded(root=root, bundles={row['bundle'] for row in rows}, now=now, idle=idle,
                                  is_installing=lambda: False, cancelled=cancelled)
    if blocked:
        return dict(removed=removed, skipped=[f"{row['path']}: {blocked}" for row in rows], regained=0)
    eligible = {row['path'] for row in current}
    for row in rows:
        path = Path(row['path'])
        if cancelled():
            skipped.append(f'{path}: Stopped before removal.')
            continue
        if row['path'] not in eligible:
            skipped.append(f'{path}: The copy changed, is gone or is now the newest for its device.')
            continue
        try:
            size = _allocated(path)
            shutil.rmtree(path)  # never follows links inside the tree
            regained += size
            removed.append(str(path))
        except OSError as error:
            skipped.append(f'{path}: {error}')
            continue
        try:
            path.parent.rmdir()  # the build folder, once no device copy remains
        except OSError:
            pass
    return dict(removed=removed, skipped=skipped, regained=regained)


def sweep(*, root=None, bundles=None, now=None, is_installing=None, cancelled=lambda: False):
    """Find and remove superseded copies in one step; a block is reported as skipped."""
    rows, blocked = superseded(root=root, bundles=bundles, now=now, is_installing=is_installing,
                               cancelled=cancelled)
    if blocked:
        return dict(removed=[], skipped=[blocked], regained=0)
    return remove(rows, root=root, now=now, is_installing=is_installing, cancelled=cancelled)


def main(argv=None):
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--apply', action='store_true', help='Remove the superseded copies; otherwise list them')
    parser.add_argument('--bundle', action='append', help='Only this bundle identifier (repeatable)')
    args = parser.parse_args(argv)
    if args.apply:
        result = sweep(bundles=args.bundle)
        print(json.dumps(dict(result, removed=len(result['removed'])), indent=1))
        return 0 if not result['skipped'] or result['removed'] else 1
    rows, blocked = superseded(bundles=args.bundle)
    print(json.dumps(dict(blocked=blocked, superseded=len(rows),
                          by_app={b: sum(1 for r in rows if r['bundle'] == b)
                                  for b in sorted({r['bundle'] for r in rows})}), indent=1))
    return 1 if blocked else 0


if __name__ == '__main__':
    sys.exit(main())
