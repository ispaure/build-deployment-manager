# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Read-only physical-device inventory and the Manager's verified install history."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import socket
import subprocess

from .device_catalog import PLATFORM_LABELS

PLATFORMS = tuple(PLATFORM_LABELS)
APPLE_SYSTEMS = {'ios': 'iOS', 'tvos': 'tvOS', 'watchos': 'watchOS'}
FILE_DIGEST = re.compile(r'[0-9a-f]{64}')


def catalog_path(directory, platform):
    return Path(directory) / 'configuration' / 'devices' / (platform + '.ini')


def catalog_devices(directory):
    """[{id, label, platform, opens}] for every device in the shared catalog."""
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
    """(app id, version, build) from any project's install receipt.

    The identity read back from the device sits under ``installed`` or
    ``installed_identity``; flat receipts carry it at the top level, the build
    under ``bundleVersion``, ``versionCode``, ``build_number`` or ``build``.
    """
    installed = next((receipt[key] for key in ('installed', 'installed_identity')
                      if isinstance(receipt.get(key), dict)), {})
    source = receipt.get('source') if isinstance(receipt.get('source'), dict) else {}
    app = (installed.get('bundleIdentifier') or receipt.get('bundleIdentifier') or receipt.get('bundle_id')
           or installed.get('packageName') or receipt.get('packageName') or receipt.get('package_name') or '')
    version = (installed.get('version') or receipt.get('version') or installed.get('versionName')
               or receipt.get('versionName') or source.get('app_version') or '')
    build = (installed.get('bundleVersion') or receipt.get('bundleVersion') or installed.get('versionCode')
             or receipt.get('versionCode') or receipt.get('build_number') or receipt.get('build') or '')
    return str(app), str(version), str(build)


def recorded_install(receipt, device):
    """Whether a passed install step's receipt records this install on ``device``.

    A receipt saying ``"status": "installed"`` does. One with no status at all
    does too when it names the device and the app, as plain receipts from
    project tooling do: the step that wrote it passed. Any other status, another
    device or no app does not.
    """
    if not isinstance(receipt, dict) or receipt.get('device', device) != device:
        return False
    if 'status' in receipt:
        return receipt['status'] == 'installed'
    return receipt.get('device') == device and bool(receipt_identity(receipt)[0])


def _source_fingerprint(source):
    """Identity of the captured files, independent of recipients and signing."""
    files = source.get('files_sha256') if isinstance(source, dict) else None
    if not isinstance(files, dict) or not files or not all(
            path and isinstance(digest, str) and FILE_DIGEST.fullmatch(digest)
            for path, digest in files.items()):
        return ''
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode('utf-8')).hexdigest()


def _package_build_times(plan, passed):
    times = {}
    for phase in plan.get('phases', []):
        effect = phase.get('effect', 'inherit')
        if effect == 'inherit':
            effect = plan.get('effect')
        if effect != 'build':
            continue
        result = passed.get(phase.get('id'), {})
        built_at = _utc(result.get('finished_at'), fallback='')
        if not built_at:
            continue
        for artifact in result.get('artifacts') or ():
            digest = artifact.get('sha256') if isinstance(artifact, dict) else None
            if isinstance(digest, str) and digest:
                times[digest] = min(times.get(digest, built_at), built_at)
    return times


def _settled_builds(plan, result):
    """Whether every step short of delivery passed: a failed check disqualifies the run's builds.

    A locked phone or an upload that failed says nothing about the build itself.
    """
    effects = {phase.get('id'): (phase.get('effect') if phase.get('effect', 'inherit') != 'inherit'
                                 else plan.get('effect'), phase.get('kind')) for phase in plan.get('phases', [])}
    for row in result.get('phases', []):
        effect, kind = effects.get(row.get('id'), ('', ''))
        if effect in ('deploy', 'upload', 'publish', 'dispatch') or kind == 'connection':
            continue
        if row.get('status') in ('failed', 'timeout', 'error', 'cancelled', 'unknown', 'running'):
            return False
    return True


def run_packages(result_path, saved=None, *, settled=True):
    """The packages one saved run built: [{step, name, sha256, paths, built_at, run, source_fingerprint}].

    ``settled`` leaves out a run whose checks failed.
    """
    folder = Path(result_path).parent
    plan, result = saved or (_read_json(folder / 'plan.json'), _read_json(result_path) or {})
    if not plan or settled and not _settled_builds(plan, result):
        return []
    built = {phase.get('id') for phase in plan.get('phases', [])
             if (phase.get('effect') if phase.get('effect', 'inherit') != 'inherit' else plan.get('effect')) == 'build'}
    fingerprint, packages = None, []
    for row in result.get('phases', []):
        if row.get('id') not in built or row.get('status') != 'passed':
            continue
        for artifact in row.get('artifacts') or ():
            if not isinstance(artifact, dict) or not FILE_DIGEST.fullmatch(str(artifact.get('sha256') or '')):
                continue
            original = str(artifact.get('original_path') or artifact.get('path') or '')
            if Path(original).suffix.casefold() not in ('.zip', '.ipa', '.apk'):
                continue
            if fingerprint is None:
                fingerprint = _source_fingerprint(plan.get('source'))
            packages.append(dict(step=row['id'], name=Path(original).name, sha256=artifact['sha256'],
                                 paths=[path for path in (artifact.get('path'), original) if path],
                                 built_at=_utc(row.get('finished_at'), fallback=''), run=str(result_path),
                                 source_fingerprint=fingerprint))
    return packages


def attach_latest_builds(installs, packages):
    """Give every install the newest build of its app: ``latest_build`` and the ``delivered`` package.

    A build counts as the same app when the same step made the same file as the package
    last installed, so another variant or a Simulator build is never offered.
    """
    newest = {}
    for row in sorted(installs, key=lambda row: row['installed_at'], reverse=True):
        newest.setdefault((row['app'], row['platform']), row)
    kinds, beside = {}, {}
    for package in packages:
        kinds.setdefault(package['sha256'], set()).add((package['step'], package['name']))
        beside.setdefault(package['run'], set()).add((package['step'], package['name']))
    for row in installs:
        last = newest[(row['app'], row['platform'])]
        mine, theirs = kinds.get(row['sha256'], set()), kinds.get(last['sha256'], set())
        if mine and theirs and not mine & theirs and any(mine & made and theirs & made for made in beside.values()):
            last = row  # one run makes both packages: this device has another variant of the app
        same = [package for package in packages if last['sha256'] and package['sha256'] == last['sha256']]
        paths = list(dict.fromkeys([*(path for package in same for path in package['paths']),
                                    *([last['package']] if last.get('package') else [])]))
        delivered = dict(sha256=last['sha256'], paths=paths, built_at=last['built_at'], run=last['run'],
                         source_fingerprint=last['source_fingerprint'], version=last['version'], build=last['build'])
        later = [package for package in packages if any(
            (package['step'], package['name']) == (made['step'], made['name'])
            and package['built_at'] > made['built_at'] for made in same)]
        row['delivered'] = delivered
        row['latest_build'] = max(later, key=lambda package: package['built_at']) if later else delivered
        row['installer'] = last.get('installer', 'project')
    return installs


def run_installs(result_path, project, row=None, *, build_history=None, saved=None):
    """The verified device installs recorded by one saved run.

    The run's own ``device-installs/`` copy comes first; older runs fall back to
    the receipt in the prepared workspace while retention still keeps it.
    """
    folder = Path(result_path).parent
    plan, result = saved or (_read_json(folder / 'plan.json'), _read_json(result_path) or {})
    if not plan:
        return []
    passed = {phase.get('id'): phase for phase in result.get('phases', []) if phase.get('status') == 'passed'}
    build_times = _package_build_times(plan, passed)
    if build_history is not None:
        for digest, moment in build_times.items():
            build_history[digest] = min(build_history.get(digest, moment), moment)
    fingerprint = None
    installs = []
    for phase in plan.get('phases', []):
        argv = [str(value) for value in phase.get('argv', [])]
        device, receipt_path = _argument(argv, '--device'), _argument(argv, '--receipt')
        if not device or not receipt_path or phase.get('effect') != 'deploy' or phase.get('id') not in passed:
            continue
        kept = folder / 'device-installs' / (str(phase['id']) + '.json')
        receipt = (_read_json(kept) if kept.is_file() else _read_json(receipt_path)
                   or _retained_receipt(passed[phase['id']], receipt_path, folder))
        if not recorded_install(receipt, device):
            continue
        moment = receipt.get('installed_at') or passed[phase['id']].get('finished_at')
        if not moment:
            try:
                moment = datetime.fromtimestamp(Path(receipt_path).stat().st_mtime, timezone.utc).isoformat()
            except OSError:
                continue
        app, version, build = receipt_identity(receipt)
        if fingerprint is None:
            fingerprint = _source_fingerprint(plan.get('source'))
        digest = receipt.get('package_sha256')
        if not isinstance(digest, str):
            digest = ''
        installed_at = _utc(moment)
        built_at = build_times.get(digest, '')
        installs.append(dict(device=device, project=project, app=app, version=version, build=build,
                             platform=receipt.get('platform', ''), sha256=digest,
                             source_fingerprint=fingerprint,
                             built_at=built_at if built_at <= installed_at else '',
                             installed_at=installed_at, run=str(result_path),
                             package=_argument(argv, '--package') or '',
                             expires=str(receipt.get('profile_expires') or ''),
                             installer='manager' if 'build_manager.device_install' in argv else 'project',
                             operation=(row or {}).get('operation') or result.get('operation', '')))
    return installs


def _retained_receipt(result, receipt_path, folder):
    """The run's own artifacts copy of a receipt whose prepared original is gone, or None.

    A receipt the step declared as an artifact is copied into the run's ``artifacts/``
    and recorded with its ``original_path``; only a copy inside this run folder counts.
    """
    for artifact in result.get('artifacts') or ():
        if not isinstance(artifact, dict) or artifact.get('original_path') != receipt_path:
            continue
        path = Path(str(artifact.get('path') or ''))
        try:
            path.resolve().relative_to(folder.resolve())
        except (OSError, ValueError):
            continue
        receipt = _read_json(path)
        if receipt is not None:
            return receipt
    return None


def _utc(moment, *, fallback=None):
    """ISO time in UTC, so installs from different writers sort together."""
    try:
        value = datetime.fromisoformat(str(moment).replace('Z', '+00:00'))
    except ValueError:
        return str(moment) if fallback is None else fallback
    if value.tzinfo is None:
        value = value.astimezone()
    return value.astimezone(timezone.utc).isoformat()


_read_runs = {}  # result path: (its time and size, installs, packages, build times)


def _run_records(row, project):
    """(installs, packages, build times) of one saved run, kept in memory while its report is unchanged."""
    path = Path(row['path'])
    try:
        state = path.stat()
    except OSError:
        return [], [], {}
    signature = (state.st_mtime_ns, state.st_size, project)
    known = _read_runs.get(str(path))
    if known is None or known[0] != signature:
        saved, times = (_read_json(path.parent / 'plan.json'), _read_json(path) or {}), {}
        installs = run_installs(path, project, row, build_history=times, saved=saved)
        known = _read_runs[str(path)] = (signature, installs, run_packages(path, saved), times)
    return [dict(install) for install in known[1]], known[2], known[3]


def install_history(registry, cancelled=lambda: False, limit=100, only=None):
    """Every verified install in the projects' saved runs, or in one project's, newest first."""
    from .bridge import ProjectBridge
    from .history import recent_runs
    from .test_storage import run_listing
    installs = []
    for key, project in registry.read()['projects'].items():
        if cancelled():
            break
        if only is not None and key != only:
            continue
        try:
            primary, extras, plan_required = run_listing(ProjectBridge(registry, key))
            rows = recent_runs(primary, limit, cancelled, extra_directories=extras,
                               plan_required=plan_required) if primary else []
        except Exception:  # a moved or broken checkout only hides its own installs
            continue
        name = project.get('name') or key
        project_installs, build_history, packages = [], {}, []
        for row in rows:
            if row.get('path'):
                installs_here, built, times = _run_records(row, name)
                project_installs += installs_here
                packages += built
                for digest, moment in times.items():
                    build_history[digest] = min(build_history.get(digest, moment), moment)
        # Delivery-only runs can reuse an older package. Its exact digest ties
        # the receipt to a saved build, including builds that had no installs.
        for install in project_installs:
            timestamp = build_history.get(install['sha256'], '')
            if not install['built_at'] and timestamp and timestamp <= install['installed_at']:
                install['built_at'] = timestamp
        installs.extend(dict(row, project_key=key) for row in attach_latest_builds(project_installs, packages))
    return sorted(installs, key=lambda row: row['installed_at'], reverse=True)


def device_builds(installs, device):
    """Compare each installed app with the latest recorded delivery on its platform."""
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
        built = row.get('latest_build') or {}
        if built.get('sha256') and built['sha256'] not in (newer['sha256'], row['sha256']):
            # A build made since the last install anywhere: nothing has it yet.
            newer = dict(newer, **built, version='', build='', device='', installed_at='')
        elif (newer['installed_at'] <= row['installed_at']
                or row['sha256'] and newer['sha256'] == row['sha256']):
            latest.append(dict(row, build_status='latest', newer=None))
            continue
        here, there = row.get('source_fingerprint'), newer.get('source_fingerprint')
        if not here or not there:
            status = 'source_unknown'
        else:
            status = 'same_source' if here == there else 'source_differs'
        latest.append(dict(row, build_status=status, newer=newer))
    return sorted(latest, key=lambda row: row['project'].casefold())


def project_app_ids(registry, platform):
    """Bundle IDs the Hub may display. Registered projects can declare companion identities."""
    from .registry import read_project_descriptor

    identities = {}
    for row in registry.read()['projects'].values():
        try:
            descriptor, _ = read_project_descriptor(row['root'])
        except (OSError, ValueError):
            continue
        declared = descriptor.get('installed_apps', {})
        bundles = declared.get(platform, []) if isinstance(declared, dict) else []
        if not isinstance(bundles, list):
            continue
        if platform == 'ios':
            apple = descriptor.get('apple_signing') or {}
            settings = descriptor.get('settings') or {}
            flight = settings.get('testflight.bundle_id') or {}
            bundle = apple.get('bundle_id') or flight.get('value') or descriptor['project_id']
            bundles = [*bundles, bundle]
        for bundle in bundles:
            if isinstance(bundle, str) and re.fullmatch(r'[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+', bundle):
                identities[bundle] = row['name']
    return identities


def apple_source(app):
    """Use device evidence, never infer that a store build came through TestFlight."""
    if app.get('BetaApp') is True or app.get('betaApp') is True:
        return 'TestFlight'
    if app.get('builtByDeveloper') is True:
        return 'Development'
    if app.get('builtByDeveloper') is False:
        return 'App Store' if app.get('BetaApp') is False or app.get('betaApp') is False else 'App Store / TestFlight'
    return 'Unknown'


def apple_apps(device, identities):
    """Ask for store apps as well as development apps and retain only registered IDs."""
    from .apple_devices import device_json

    if not identities:
        return {}
    apps = device_json(['device', 'info', 'apps', '--include-all-apps', '--device', device], timeout=18).get('apps')
    if not isinstance(apps, list):
        raise ValueError('Xcode did not return a list of installed apps.')
    result = {}
    for app in apps:
        if not isinstance(app, dict):
            continue
        identifier = app.get('bundleIdentifier')
        if isinstance(identifier, str) and identifier in identities:
            result[identifier] = dict(project=identities[identifier], app=identifier,
                                      version=str(app.get('version') or ''), build=str(app.get('bundleVersion') or ''),
                                      source=apple_source(app))
    return result


def updatable(row):
    """Whether the device has an older build of this app than the newest one the Manager kept a record of.

    A store or TestFlight copy never counts: replacing it with a development build is a choice.
    """
    if not row.get('latest_build') or row.get('source') in ('TestFlight', 'App Store', 'App Store / TestFlight'):
        return False
    if row['build_status'] in ('source_differs', 'source_unknown'):
        return True
    if row['build_status'] != 'on_device':
        return False
    latest = row['latest_build']
    return (row.get('version'), row.get('build')) != (latest.get('version'), latest.get('build'))


def live_device_builds(recorded, observed, platform, installs=()):
    """Join rows to exact observed builds instead of reporting stale receipts as installed."""
    known = {}
    for row in installs:  # an app whose copy here has no matching receipt can still have a newer build
        if row.get('latest_build') and row['platform'] == platform:
            known.setdefault(row['app'], {key: row[key] for key in ('latest_build', 'delivered', 'installer',
                                                                   'project_key') if key in row})
    if observed is None:
        return [dict(row, source='Manager receipt') for row in recorded]
    by_id = {row['app']: row for row in recorded}
    builds = []
    for bundle, app in observed.items():
        receipt = by_id.get(bundle)
        if (receipt and app['version'] and app['build'] and app['source'] in ('Development', 'Unknown')
                and (receipt['version'], receipt['build']) == (app['version'], app['build'])):
            builds.append(dict(receipt, source='Development', verified=True))
        else:
            builds.append(dict(app, platform=platform, installed_at='', operation='', sha256='',
                               build_status='on_device', verified=True, **known.get(bundle, {})))
    return sorted(builds, key=lambda row: (row['project'].casefold(), row['app']))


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
        system = APPLE_SYSTEMS.get(str(hardware.get('platform', 'ios')).casefold(), 'iOS')
        statuses[device] = dict(
            reachable=reachable,
            connection=('Connected by USB' if wired and connected else 'Connected' if connected else
                        'On the local network' if addresses else 'Not reachable'),
            addresses=addresses, hostname=bonjour, model=hardware.get('marketingName') or hardware.get('productType', ''),
            os=(system + ' ' + properties['osVersionNumber']) if properties.get('osVersionNumber') else '',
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
    apple = [device for platform in APPLE_SYSTEMS for device in by_platform[platform]]
    if apple:
        statuses.update(ios_status(apple))
    if by_platform['android']:
        statuses.update(android_status(by_platform['android']))
    return statuses
