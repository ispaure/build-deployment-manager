# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The simulators and emulators running now, and which project uses each. Reading never changes one.

A simulator belongs to a project when the project borrowed it from the shared pool,
created it through the Manager, runs its app on it, or has a tool from its checkout
using it. One that none of these explains is listed with no project.
"""
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys

DISPLAY = re.compile(r'--display=(\d+)\s+(\S[^\n]*)')
_APP = re.compile(r'/CoreSimulator/Devices/([0-9A-Fa-f-]{36})/data/Containers/Bundle/Application/[^/]+/([^/]+\.app)/')


class Gone(RuntimeError):
    """The device stopped, or its screen cannot be read."""


def running_apps(rows, read=None):
    """{UDID: {bundle ID: app name}} of the apps running in simulators, from process command lines."""
    read = read or _bundle_id
    found = {}
    for _, _, command in rows:
        match = _APP.search(command)
        if match and command.startswith('/'):
            bundle = read(command[:match.end()])
            if bundle:
                found.setdefault(match[1].upper(), {})[bundle] = match[2].removesuffix('.app')
    return found


def _bundle_id(folder):
    try:
        with open(Path(folder) / 'Info.plist', 'rb') as file:
            return str(plistlib.load(file).get('CFBundleIdentifier') or '')
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ''


def in_checkout(command, root):
    """Whether a command line names something inside a checkout (and not a sibling with a longer name)."""
    return bool(root) and re.search(re.escape(str(root).rstrip('/')) + r'(?=[/\s"\']|$)', command) is not None


def attribute(simulators, projects, *, owners, leases, apps, bundles, commands):
    """Add ``projects`` (registration keys), ``purpose`` and ``running`` to each simulator row."""
    by_id = {row.get('project_id'): key for key, row in projects.items()}
    by_name = {row.get('name'): key for key, row in projects.items()}

    def key_of(record):
        return by_id.get(record.get('project_id')) or by_name.get(record.get('project'))
    for row in simulators:
        udid, keys, purpose = row['id'], [], ''
        lease = next((lease for lease in leases if str(lease.get('udid', '')).upper() == udid
                      and lease.get('state') == 'active'), None)
        kind, record = owners.get(udid, ('', {}))
        source = lease if lease else record if kind == 'recorded' else None
        if source:
            keys.append(key_of(source))
            purpose = str(source.get('purpose') or '')
        running = apps.get(udid, {})
        keys += [bundles.get(bundle) for bundle in running]
        if not any(keys):
            naming = [command for command in commands if udid in command.upper()]
            keys += [key for key, project in projects.items()
                     if any(in_checkout(command, project.get('root')) for command in naming)]
        row.update(projects=list(dict.fromkeys(key for key in keys if key)), purpose=purpose,
                   running=sorted(running.values()))
    return simulators


def bundle_owners(registry):
    """{bundle ID: registration key} for the apps the registered projects declare."""
    from .registry import read_project_descriptor
    owners = {}
    for key, row in registry.read()['projects'].items():
        try:
            descriptor, _ = read_project_descriptor(row['root'])
        except (OSError, ValueError):
            continue
        declared = descriptor.get('installed_apps') if isinstance(descriptor.get('installed_apps'), dict) else {}
        flight = (descriptor.get('settings') or {}).get('testflight.bundle_id') or {}
        values = [descriptor['project_id'], (descriptor.get('apple_signing') or {}).get('bundle_id'),
                  flight.get('value') if isinstance(flight, dict) else None]
        values += [bundle for bundles in declared.values() if isinstance(bundles, list) for bundle in bundles]
        for value in values:
            if isinstance(value, str) and value:
                owners.setdefault(value, key)
    return owners


def active(registry):
    """[{kind, id, name, system, projects, purpose, running}] of every running simulator and emulator."""
    from .idle_reaper import _owners, booted, processes
    projects = registry.read()['projects']
    commands = processes()
    rows = []
    if sys.platform == 'darwin':
        from .simulator_pool import pool_status
        rows = [dict(kind='simulator', id=row['udid'], name=row['name'], system=system_name(row['runtime']))
                for row in booted()]
        if rows:
            try:
                owners, leases = _owners(), pool_status()
            except (OSError, ValueError):
                owners, leases = {}, []
            attribute(rows, projects, owners=owners, leases=leases, apps=running_apps(commands),
                      bundles=bundle_owners(registry), commands=[command for _, _, command in commands])
    return rows + emulators(projects, commands)


def system_name(runtime):
    """'iOS-27-3' as 'iOS 27.3'."""
    name, _, version = runtime.partition('-')
    return (name + ' ' + version.replace('-', '.')).strip()


def emulators(projects, commands):
    # Asking adb would start its server: only when an emulator process exists.
    if not any(name.startswith(('qemu-system', 'emulator')) for _, name, _ in commands):
        return []
    from .activity import EMULATORS, read
    from .app_launch import LaunchError, android_tools, running_emulators
    try:
        adb, _ = android_tools()
        found = running_emulators(adb)
    except (LaunchError, OSError, subprocess.SubprocessError):
        return []
    records = {row.get('name'): row for row in read(EMULATORS) if row['live']}
    rows = []
    for serial, name in found.items():
        record = records.get(name, {})
        naming = [command for _, _, command in commands if name and name in command]
        keys = [key for key, project in projects.items() if project.get('name') == record.get('project')
                or any(in_checkout(command, project.get('root')) for command in naming)]
        rows.append(dict(kind='emulator', id=serial, name=record.get('model') or name or serial, system='Android',
                         projects=keys, purpose='', running=[]))
    return rows


# Showing one -----------------------------------------------------------------

def displays(message):
    """[(number, label)] simctl names when a simulator has several screens, such as an iPhone Duo."""
    return [(int(number), label.strip()) for number, label in DISPLAY.findall(message)]


def screenshot(row, *, display=None, run=subprocess.run):
    """(image bytes, displays) of the device's screen now."""
    if row['kind'] == 'emulator':
        from .app_launch import LaunchError, android_tools
        try:
            adb, _ = android_tools()
            result = run([str(adb), '-s', row['id'], 'exec-out', 'screencap', '-p'], capture_output=True, timeout=15)
        except (LaunchError, OSError, subprocess.SubprocessError) as error:
            raise Gone(str(error)) from None
        if result.returncode or not result.stdout:
            raise Gone('The emulator is no longer running.')
        return result.stdout, []
    from tempfile import TemporaryDirectory
    with TemporaryDirectory(prefix='build-manager-screen-') as folder:
        path = Path(folder) / 'screen.jpg'

        def capture(number):
            try:
                return run(['xcrun', 'simctl', 'io', row['id'], 'screenshot', '--type=jpeg',
                            *(['--display=' + str(number)] if number is not None else []), str(path)],
                           capture_output=True, text=True, timeout=15)
            except (OSError, subprocess.SubprocessError) as error:
                raise Gone(str(error)) from None
        result, found = capture(display), []
        if not path.is_file():
            found = displays(result.stderr or '')
            if found and display is None:
                # Only the lit screen of a folding phone shows anything; a black one compresses to
                # almost nothing. Offer the lit one first.
                images = {}
                for number, _ in found:
                    path.unlink(missing_ok=True)
                    capture(number)
                    if path.is_file():
                        images[number] = path.read_bytes()
                found = sorted((entry for entry in found if entry[0] in images), key=lambda entry: -len(images[entry[0]]))
                if found:
                    return images[found[0][0]], found
        try:
            return path.read_bytes(), found
        except OSError:
            raise Gone('The simulator is no longer running.') from None


def open_window(row):
    """Bring the simulator up in Apple's Simulator app."""
    if row['kind'] != 'simulator':
        raise Gone('This emulator runs without a window. Use the live view.')
    result = subprocess.run(['/usr/bin/open', '-a', 'Simulator', '--args', '-CurrentDeviceUDID', row['id']],
                            capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise Gone((result.stderr or 'The Simulator app could not be opened.').strip())
