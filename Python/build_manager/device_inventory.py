# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""What the Devices page shows: the shared test devices, the builds each project last
installed on them, and whether each device can be reached right now.

Install history comes only from saved runs: every device install step names
``--device`` and ``--receipt``, and a receipt with ``status: installed`` records
the app, its version and the package's SHA-256. Nothing here installs, opens or
reads an app on a device. Reachability uses the same read-only listings as the
install readiness checks (``devicectl list devices``, ``adb``) and the device's
Bonjour name on the local network.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import ipaddress
import json
from pathlib import Path
import re
import socket
import subprocess

PLATFORMS = ('ios', 'android')
PLATFORM_LABELS = {'ios': 'iPhone / iPad', 'android': 'Android'}


def catalog_path(directory, platform):
    return Path(directory) / 'configuration' / 'devices' / (platform + '.ini')


def catalog_devices(directory):
    """[{id, label, platform, opens}] for every device in the shared catalog, iOS first."""
    from .device_catalog import read_device_catalog
    devices = []
    for platform in PLATFORMS:
        path = catalog_path(directory, platform)
        if not path.is_file():
            continue
        labels, opens = read_device_catalog(path)
        devices += [dict(id=key, label=label, platform=platform, opens=opens.get(key, False))
                    for key, label in labels.items()]
    return devices


def _argument(argv, name):
    try:
        return argv[argv.index(name) + 1]
    except (ValueError, IndexError):
        return None


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def receipt_identity(receipt):
    """(app id, version, build) from any project's install receipt."""
    installed = receipt.get('installed') if isinstance(receipt.get('installed'), dict) else {}
    source = receipt.get('source') if isinstance(receipt.get('source'), dict) else {}
    app = (installed.get('bundleIdentifier') or receipt.get('bundleIdentifier') or receipt.get('bundle_id')
           or installed.get('packageName') or receipt.get('packageName') or receipt.get('package_name') or '')
    version = (installed.get('version') or receipt.get('version') or installed.get('versionName')
               or receipt.get('versionName') or source.get('app_version') or '')
    build = (installed.get('bundleVersion') or receipt.get('bundleVersion') or installed.get('versionCode')
             or receipt.get('versionCode') or receipt.get('build_number') or '')
    return str(app), str(version), str(build)


def run_installs(result_path, project, row=None):
    """The verified device installs recorded by one saved run.

    The run's own ``device-installs/`` copy comes first; older runs fall back to
    the receipt in the prepared workspace while retention still keeps it.
    """
    folder = Path(result_path).parent
    plan = _read_json(folder / 'plan.json')
    result = _read_json(result_path) or {}
    if not plan:
        return []
    finished = {phase.get('id'): phase.get('finished_at') or '' for phase in result.get('phases', [])
                if phase.get('status') == 'passed'}
    installs = []
    for phase in plan.get('phases', []):
        argv = [str(value) for value in phase.get('argv', [])]
        device, receipt_path = _argument(argv, '--device'), _argument(argv, '--receipt')
        if not device or not receipt_path or phase.get('effect') != 'deploy' or phase.get('id') not in finished:
            continue
        kept = folder / 'device-installs' / (str(phase['id']) + '.json')
        receipt = _read_json(kept) if kept.is_file() else _read_json(receipt_path)
        if not receipt or receipt.get('status') != 'installed' or receipt.get('device', device) != device:
            continue
        moment = receipt.get('installed_at') or finished[phase['id']]
        if not moment:
            try:
                moment = datetime.fromtimestamp(Path(receipt_path).stat().st_mtime, timezone.utc).isoformat()
            except OSError:
                continue
        app, version, build = receipt_identity(receipt)
        installs.append(dict(device=device, project=project, app=app, version=version, build=build,
                             platform=receipt.get('platform', ''), sha256=receipt.get('package_sha256', ''),
                             installed_at=_utc(moment), run=str(result_path),
                             operation=(row or {}).get('operation') or result.get('operation', '')))
    return installs


def _utc(moment):
    """ISO time in UTC, so installs from different writers sort together."""
    try:
        value = datetime.fromisoformat(str(moment).replace('Z', '+00:00'))
    except ValueError:
        return str(moment)
    if value.tzinfo is None:
        value = value.astimezone()
    return value.astimezone(timezone.utc).isoformat()


def install_history(registry, cancelled=lambda: False, limit=100):
    """Every verified install in the projects' saved runs, newest first."""
    from .bridge import ProjectBridge
    from .history import recent_runs
    from .test_storage import run_listing
    installs = []
    for key, project in registry.read()['projects'].items():
        if cancelled():
            break
        try:
            primary, extras, plan_required = run_listing(ProjectBridge(registry, key))
            rows = recent_runs(primary, limit, cancelled, extra_directories=extras,
                               plan_required=plan_required) if primary else []
        except Exception:  # a moved or broken checkout only hides its own installs
            continue
        name = project.get('name') or key
        for row in rows:
            if row.get('path'):
                installs += run_installs(row['path'], name, row)
    return sorted(installs, key=lambda row: row['installed_at'], reverse=True)


def device_builds(installs, device):
    """The newest install of each project's app on one device, with an up-to-date verdict.

    A build is outdated when a different package of the same app went to another
    device later: that is the newest build the Manager has delivered anywhere.
    """
    newest = {}
    for row in installs:  # newest first
        newest.setdefault((row['project'], row['app'], row['platform']), row)
    latest, seen = [], set()
    for row in installs:
        identity = (row['project'], row['app'], row['platform'])
        if row['device'] != device or identity in seen:
            continue
        seen.add(identity)
        newer = newest[identity]
        outdated = newer is not row and newer['sha256'] != row['sha256'] and newer['installed_at'] > row['installed_at']
        latest.append(dict(row, outdated=outdated, newer=newer if outdated else None))
    return sorted(latest, key=lambda row: row['project'].casefold())


# Reachability ----------------------------------------------------------------

def _private_first(addresses):
    def rank(value):
        address = ipaddress.ip_address(value)
        return (address.is_link_local, not address.is_private, value)
    return sorted(set(addresses), key=rank)


def resolve_local(name, timeout=3.0):
    """IPv4 addresses of a Bonjour host name such as ``iPhone-15-Pro-Max.local``."""
    if not name or not re.fullmatch(r'[A-Za-z0-9-]{1,63}\.local', name):
        return []
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(socket.getaddrinfo, name, None, socket.AF_INET)
        try:
            rows = future.result(timeout)
        except Exception:
            return []
    return _private_first(row[4][0] for row in rows)


def ios_status(devices):
    """{UDID: status} for catalog iOS devices from Xcode's paired-device list."""
    from .apple_devices import device_json
    try:
        listed = device_json(['list', 'devices'], timeout=20)['devices']
    except Exception as error:
        return {device: dict(reachable=None, connection='Xcode device service unavailable', detail=str(error))
                for device in devices}
    statuses = {}
    for device in devices:
        row = next((row for row in listed if device in (
            row.get('identifier'), (row.get('hardwareProperties') or {}).get('udid'))), None)
        if row is None:
            statuses[device] = dict(reachable=False, connection='Not paired with this Mac')
            continue
        connection = row.get('connectionProperties') or {}
        hardware = row.get('hardwareProperties') or {}
        properties = row.get('deviceProperties') or {}
        hostnames = [name for name in connection.get('potentialHostnames') or [] if name.endswith('.coredevice.local')]
        bonjour = hostnames[0].replace('.coredevice.local', '.local') if hostnames else ''
        addresses = resolve_local(bonjour)
        wired = connection.get('transportType') == 'wired'
        connected = connection.get('tunnelState') == 'connected'
        reachable = (wired and connected) or bool(addresses) or connected
        statuses[device] = dict(
            reachable=reachable,
            connection=('Connected by USB' if wired and connected else 'Connected' if connected else
                        'On the local network' if addresses else 'Not reachable'),
            addresses=addresses, hostname=bonjour, model=hardware.get('marketingName') or hardware.get('productType', ''),
            os=('iOS ' + properties['osVersionNumber']) if properties.get('osVersionNumber') else '',
            name=properties.get('name', ''), last_seen=connection.get('lastConnectionDate', ''))
    return statuses


def android_status(devices):
    """{serial: status} for catalog Android devices from adb (USB or wireless debugging)."""
    from .device_install import adb
    try:
        tool = adb()
    except ValueError as error:
        return {device: dict(reachable=None, connection='adb unavailable', detail=str(error)) for device in devices}

    def run(*arguments):
        try:
            result = subprocess.run([tool, *arguments], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return ''
        return result.stdout if not result.returncode else ''

    attached = {}
    for line in run('devices', '-l').splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == 'device':
            target = parts[0]
            serial = target if ':' not in target else run('-s', target, 'shell', 'getprop', 'ro.serialno').strip()
            attached[serial or target] = (target, dict(item.split(':', 1) for item in parts[2:] if ':' in item))
    advertised = {}
    for line in run('mdns', 'services').splitlines():
        for device in devices:
            if device in line:
                endpoint = line.split()[-1]
                if re.fullmatch(r'[0-9.]+:\d+', endpoint):
                    advertised[device] = endpoint.rsplit(':', 1)[0]
    statuses = {}
    for device in devices:
        if device in attached:
            target, info = attached[device]
            address = target.rsplit(':', 1)[0] if ':' in target else ''
            if not address:
                route = run('-s', target, 'shell', 'ip', '-f', 'inet', 'addr', 'show', 'wlan0')
                found = re.search(r'inet (\d+\.\d+\.\d+\.\d+)', route)
                address = found.group(1) if found else ''
            release = run('-s', target, 'shell', 'getprop', 'ro.build.version.release').strip()
            statuses[device] = dict(reachable=True,
                                    connection='Connected by Wi‑Fi debugging' if ':' in target else 'Connected by USB',
                                    addresses=[address] if address else [], model=info.get('model', '').replace('_', ' '),
                                    os=('Android ' + release) if release else '')
        elif device in advertised:
            statuses[device] = dict(reachable=True, connection='Wireless debugging available',
                                    addresses=[advertised[device]])
        else:
            statuses[device] = dict(reachable=False, connection='Not connected',
                                    detail='Connect it by USB or turn on wireless debugging.')
    return statuses


def device_statuses(devices):
    """Reachability for every catalog device: {device id: status}."""
    by_platform = {platform: [row['id'] for row in devices if row['platform'] == platform] for platform in PLATFORMS}
    statuses = {}
    if by_platform['ios']:
        statuses.update(ios_status(by_platform['ios']))
    if by_platform['android']:
        statuses.update(android_status(by_platform['android']))
    return statuses
