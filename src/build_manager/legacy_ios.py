# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""iPhones and iPads that Xcode's CoreDevice cannot reach: iOS 16 and older.

`devicectl` only manages iOS 17 and later, and Xcode 16 dropped debugging for
older systems, yet a Mac still pairs with those devices through usbmuxd and
lockdown, as Finder does. This module drives them with the external
pymobiledevice3 command-line tool, found like adb: `BUILD_MANAGER_PYMOBILEDEVICE3`,
then PATH, then ~/.local/bin. The Manager itself keeps no dependency on it;
install it once with `uv tool install pymobiledevice3`.

Devices must be connected by USB, unlocked once and trusted ("Trust This
Computer"). Only installing, reading the installed version and copying files
into an app's Documents are offered: launching apps on these systems needs the
developer disk image and a debugger, which current Xcode no longer provides.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess

TOOL = 'BUILD_MANAGER_PYMOBILEDEVICE3'
INSTALL_HINT = 'Install pymobiledevice3 for iPhones and iPads on iOS 16 and older: uv tool install pymobiledevice3'
LEGACY_BEFORE = 17  # CoreDevice (devicectl) manages iOS 17 and later


class ToolMissing(ValueError):
    """pymobiledevice3 is not installed."""


def tool():
    """The pymobiledevice3 executable, or ToolMissing."""
    candidates = [os.environ.get(TOOL), shutil.which('pymobiledevice3'), str(Path.home() / '.local/bin/pymobiledevice3')]
    for candidate in filter(None, candidates):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise ToolMissing(INSTALL_HINT)


def run(*arguments, timeout=60, parse=True):
    """Run one pymobiledevice3 command; return its JSON output (or text when parse is False)."""
    try:
        result = subprocess.run([tool(), *arguments], capture_output=True, text=True, timeout=timeout,
                                env=dict(os.environ, NO_COLOR='1', TERM='dumb'))
    except subprocess.TimeoutExpired as error:
        raise RuntimeError('pymobiledevice3 did not finish: ' + ' '.join(arguments[:2]) + '.') from error
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError('pymobiledevice3 ' + ' '.join(arguments[:2]) + ' failed: ' + (detail[-1] if detail else
                           'exit code ' + str(result.returncode)))
    if not parse:
        return result.stdout
    try:
        return json.loads(result.stdout or 'null')
    except ValueError as error:
        raise RuntimeError('pymobiledevice3 returned unreadable output for ' + ' '.join(arguments[:2]) + '.') from error


def major(version):
    try:
        return int(str(version).split('.')[0])
    except ValueError:
        return 0


SUMMARY = ('UniqueDeviceID', 'DeviceName', 'ProductType', 'ProductVersion', 'BuildVersion', 'DeviceClass')


def devices():
    """USB devices that usbmuxd sees and that answer lockdown, as summaries (UniqueDeviceID, ProductVersion, …).

    Each device is asked on its own: one that is restoring, locked before its first
    trust or otherwise unwilling (a Mac's own restore-mode virtual machine shows up
    here too) is left out instead of failing the whole listing.
    """
    udids = run('usbmux', 'list', '--usb', '--simple')
    rows = []
    for udid in udids if isinstance(udids, list) else []:
        try:
            info = run('lockdown', 'info', '--udid', str(udid), timeout=30)
        except RuntimeError:
            continue
        if isinstance(info, dict) and info.get('UniqueDeviceID'):
            rows.append({key: info.get(key) for key in SUMMARY})
    return rows


def match(rows, device):
    """The one row for a UDID (case and hyphens ignored), or None."""
    wanted = device.replace('-', '').casefold()
    found = [row for row in rows if wanted in {str(row.get(key) or '').replace('-', '').casefold()
                                                for key in ('UniqueDeviceID', 'Identifier')}]
    if len(found) > 1:
        raise ValueError('More than one connected iOS device matches ' + device + '.')
    return found[0] if found else None


def is_legacy(row):
    return 0 < major(row.get('ProductVersion')) < LEGACY_BEFORE


def describe(row):
    return f"{row.get('DeviceName') or 'iOS device'} ({row.get('ProductType') or 'unknown model'}, iOS {row.get('ProductVersion') or '?'})"


def installed(device, bundle_id):
    """The installed app's identity, as device_install records it, or None."""
    apps = run('apps', 'query', '--udid', device, bundle_id)
    info = apps.get(bundle_id) if isinstance(apps, dict) else None
    if not isinstance(info, dict) or not info:
        return None
    return dict(bundleIdentifier=info.get('CFBundleIdentifier'), version=info.get('CFBundleShortVersionString'),
                bundleVersion=info.get('CFBundleVersion'))


def install(device, app):
    """Install a signed .app folder or .ipa through installation_proxy, as iTunes did."""
    from .install_progress import size_limit, tree_size
    run('apps', 'install', '--udid', device, str(app), timeout=max(900, size_limit(tree_size(app))), parse=False)


def push_documents(device, bundle_id, source, destination):
    """Copy a local file or folder into the app's Documents (house_arrest), overwriting files there."""
    run('apps', 'push', '--udid', device, '--documents', bundle_id, str(source), destination, timeout=7200, parse=False)


def main(argv=None):
    """`python -m build_manager.legacy_ios list|apps|push …`: inspect or copy files to older devices."""
    import argparse
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('list', help='connected devices iOS 16 and older')
    query = sub.add_parser('installed', help="an app's installed version")
    query.add_argument('--device', required=True)
    query.add_argument('--bundle-id', required=True)
    push = sub.add_parser('push', help="copy into an app's Documents")
    push.add_argument('--device', required=True)
    push.add_argument('--bundle-id', required=True)
    push.add_argument('source', type=Path)
    push.add_argument('destination')
    args = parser.parse_args(argv)
    if args.action == 'list':
        for row in devices():
            if is_legacy(row):
                print(row.get('UniqueDeviceID'), describe(row))
    elif args.action == 'installed':
        print(json.dumps(installed(args.device, args.bundle_id), indent=2))
    else:
        push_documents(args.device, args.bundle_id, args.source, args.destination)
    return 0


if __name__ == '__main__':
    import sys
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
