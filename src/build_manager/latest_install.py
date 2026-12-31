# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Install the newest kept build of an app on one device, without building anything.

``install`` takes one or more apps already on a device, finds the newest package
the Manager's saved runs hold for each and installs them one after the other. Every
install is an ordinary saved run in its project, with the usual checks: the exact
recorded bytes, the signing profile, the installed identity read back. One app's
failure never stops the next, and its reason stays in Transfers.

A project whose own tool installs its app keeps that tool: the install is prepared
through its ``retained_delivery_plan``.
"""
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4
import zipfile

from . import activity

OPERATION = 'Install latest build'
SEND = 'Send build'
TOKEN = 'BUILD_MANAGER_TRANSFER'
DEVICE_SDKS = {'iphoneos': 'ios', 'appletvos': 'tvos'}
STORE = ('TestFlight', 'App Store', 'App Store / TestFlight')
_PLIST = re.compile(r'(?:Payload/)?[^/]+\.app/Info\.plist')
_PROFILE = re.compile(r'(?:Payload/)?[^/]+\.app/embedded\.mobileprovision')


class CannotInstall(ValueError):
    """Why the latest build cannot go on this device, and what to do."""


def package_facts(path, *, signing=True):
    """{bundle_id, version, build, title, platform, signed} of a zipped iOS or tvOS app; {} for anything else.

    ``signing`` also decodes its profile: {udids, all_devices}.
    """
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            info = [name for name in names if _PLIST.fullmatch(name)]
            if len(info) != 1:
                return {}
            values = plistlib.loads(archive.read(info[0]))
            facts = dict(bundle_id=str(values.get('CFBundleIdentifier') or ''),
                         version=str(values.get('CFBundleShortVersionString') or ''),
                         build=str(values.get('CFBundleVersion') or ''),
                         title=str(values.get('CFBundleDisplayName') or values.get('CFBundleName') or ''),
                         platform=DEVICE_SDKS.get(str(values.get('DTPlatformName') or '').casefold(), ''))
            profile = [name for name in names if _PROFILE.fullmatch(name)]
            # The profile's plist sits in clear inside its signature. One naming no device is for the store.
            facts['signed'] = len(profile) == 1 and any(
                key in archive.read(profile[0]) for key in (b'<key>ProvisionedDevices</key>', b'<key>ProvisionsAllDevices</key>'))
            if signing and len(profile) == 1 and sys.platform == 'darwin':
                with TemporaryDirectory(prefix='build-manager-profile-') as folder:
                    copy = Path(folder) / 'embedded.mobileprovision'
                    copy.write_bytes(archive.read(profile[0]))
                    data = plistlib.loads(subprocess.check_output(
                        ['/usr/bin/security', 'cms', '-D', '-i', str(copy)], stderr=subprocess.DEVNULL, timeout=30))
                facts.update(udids=[value.replace('-', '').casefold() for value in data.get('ProvisionedDevices', [])],
                             all_devices=bool(data.get('ProvisionsAllDevices')))
                if data.get('ExpirationDate'):
                    facts['expires'] = data['ExpirationDate'].isoformat() + '+00:00'
            return facts
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, plistlib.InvalidFileException,
            subprocess.SubprocessError):
        return {}


def find_package(build, *, checked=True):
    """The kept file of a build whose bytes still match its record, or CannotInstall."""
    from commonUtils.runtime.streams import file_sha256
    if not build.get('sha256'):
        raise CannotInstall('The saved runs do not say which package was installed. Build the app again.')
    for value in build.get('paths', ()):
        path = Path(value)
        try:
            if path.is_file() and (not checked or file_sha256(path) == build['sha256']):
                return path
        except OSError:
            continue
    from .kept_builds import find
    path = find(build['sha256'])
    if path is not None and (not checked or file_sha256(path) == build['sha256']):
        return path
    raise CannotInstall('The latest build is no longer on this Mac: storage cleanup removed it. Build the app again.')


def missing_reason(row):
    """Why an app row's latest build cannot be sent, as far as a quick look tells; '' when it may."""
    if row.get('installer') != 'manager':
        return ''  # the project's own tool finds its package
    try:
        find_package(row['latest_build'], checked=False)
    except CannotInstall as error:
        return str(error)
    return ''


_packages = {}


def device_packages(result_path):
    """The packages of one saved run that a physical device can take, one per distinct file.

    Quick enough for a menu: it reads each package's directory and Info.plist, not its signing.
    Each is a run_packages row with {app, title, platform, version, build, file}.
    """
    from .device_inventory import run_packages
    path = Path(result_path)
    try:
        state = path.stat()
    except OSError:
        return []
    key = (str(path), state.st_mtime_ns, state.st_size)
    if key not in _packages:
        found = {}
        for package in run_packages(path, settled=False):
            try:
                file = find_package(package, checked=False)
            except CannotInstall:
                continue
            if file.suffix.casefold() == '.apk' or package['name'].casefold().endswith('.apk'):
                facts = dict(bundle_id='', version='', build='', title=Path(package['name']).stem, platform='android')
            else:
                facts = package_facts(file, signing=False)
                if not facts.get('platform') or not facts['signed']:
                    continue  # a Simulator, Mac, unsigned or store build
            found.setdefault(package['sha256'], dict(package, app=facts['bundle_id'], version=facts['version'],
                                                     build=facts['build'], title=facts['title'] or package['name'],
                                                     platform=facts['platform'], file=str(file)))
        if len(_packages) > 512:
            _packages.clear()
        _packages[key] = list(found.values())
    return [package for package in _packages[key] if Path(package['file']).is_file()]


def signing_issue(package, device):
    """Why a package cannot run on a device because of its signing; '' when it can, as far as known."""
    if package['platform'] == 'android':
        return ''
    facts = package_facts(package['file'])
    if 'udids' not in facts or facts['all_devices'] or device.replace('-', '').casefold() in facts['udids']:
        return ''
    return ('This build is for the App Store, not for direct installs.' if not facts['udids'] else
            'Not signed for this device. Build the app again to include it.')


def choose(row, device, label=''):
    """(package path, build) to install for an app row of the Devices page."""
    label = label or device
    build = row['latest_build']
    path = find_package(build)
    if row['platform'] == 'android':
        return path, build
    facts = package_facts(path)
    if facts.get('bundle_id') and facts['bundle_id'] != row['app']:
        raise CannotInstall('The latest package is ' + facts['bundle_id'] + ', not ' + row['app'] + '. Build the app again.')
    if 'udids' in facts and not facts['all_devices'] and device.replace('-', '').casefold() not in facts['udids']:
        raise CannotInstall('The latest build is not signed for ' + label + '. Build the app again: new builds '
                            'cover every listed device Xcode can register.')
    return path, build


def workspace_root():
    from .registry import cache_directory
    return cache_directory() / 'latest-installs'


def manager_plan(row, device, *, label, opens, token, operation=OPERATION):
    """The plan that installs a kept package with the Manager's own installer."""
    from .command_journey import DEVICE_INSTALL_BUDGET, MANAGER_SOURCE
    from .device_install import NOT_INSTALLED, checked_device
    from .models import Phase, Plan
    checked_device(device)
    path, build = choose(row, device, label)
    original = json.loads((Path(build['run']).parent / 'plan.json').read_text(encoding='utf-8'))
    platform = row['platform']
    workspace = workspace_root() / uuid4().hex
    receipt = workspace / 'receipts' / 'install.json'
    environment = dict(PYTHONPATH=os.pathsep.join((str(MANAGER_SOURCE), str(MANAGER_SOURCE.parent / 'vendor'))),
                       PYTHONHOME='', PYTHONUNBUFFERED='1')
    tool = (sys.executable, '-B', '-m', 'build_manager.device_install')
    ready = Phase('ready-device', (*tool, 'ready', platform, '--device', device), str(MANAGER_SOURCE), timeout=90,
                  environment=environment, effect='inspect', kind='connection', label='Connect to ' + label,
                  section='delivery')
    install = Phase('install-latest', (*tool, 'install', platform, '--device', device, '--package', str(path),
                    '--receipt', str(receipt), '--sha256', build['sha256'],
                    *(('--package-name' if platform == 'android' else '--bundle-id', row['app']) if row['app'] else ()),
                    *(('--open',) if opens else ()), '--budget', str(DEVICE_INSTALL_BUDGET)), str(MANAGER_SOURCE),
                    timeout=DEVICE_INSTALL_BUDGET + 60, not_performed_exit_codes=(NOT_INSTALLED,),
                    dependencies=(ready.id,), environment=dict(environment, **{TOKEN: token}), effect='deploy',
                    kind='device', approval_required=False, artifacts=(str(receipt),),
                    resources={f'device:{platform}:{device}': 1}, label='Install on ' + label, section='delivery')
    # The original source record stays, so the Devices page still knows what this build was made from.
    return Plan(original['project'], operation, original.get('source') or {}, (ready, install), str(workspace),
                effect='deploy', capacities={f'device:{platform}:{device}': 1},
                settings=dict(original_run=str(Path(build['run']).parent), package_sha256=build['sha256']),
                adapter=original.get('adapter') or {})


def project_plan(bridge, row, device):
    """The project's own delivery of its latest kept run, to this one device."""
    from .adapter_sdk import supports
    if not supports(bridge, 'retained_delivery_plan'):
        raise CannotInstall('This project installs its app with its own tool, which cannot send a saved build. '
                            'Use New run… and choose this device.')
    declared = (bridge.journey_capability or {}).get('destinations', {})
    name = next((name for name, value in declared.items() if value.get('recipient_field') and row['platform'] in (
        value.get('device_platform'), *([] if value.get('device_platform') else value.get('platforms', [])))), None)
    if name is None:
        raise CannotInstall('This project declares no delivery to this kind of device.')
    return bridge.retained_delivery_plan(str(Path(row['latest_build']['run']).parent), [name],
                                         {declared[name]['recipient_field']: json.dumps([device])})


def run_failure(report):
    """Why a run did not install, in one line."""
    if report.get('status') == 'awaiting_review':
        return 'Waiting for your approval: open the run in the project’s run history.'
    for row in report.get('phases', []):
        if row.get('status') in ('failed', 'timeout', 'unknown', 'cancelled', 'error'):
            notice = (row.get('device_notice') or {}).get('action')
            tail = [line.strip() for line in str(row.get('summary') or '').splitlines() if line.strip()]
            reason = str(notice or row.get('error') or (tail[-1] if tail else 'The step ' + row['id'] + ' failed.'))
            # The connect step says what it waits for; by now it has given up.
            return re.sub(r'^Waiting for ', 'Could not reach ', reason)[:500]
    return str(report.get('error') or 'The install did not finish.')[:500]


def excluded(row, exclude):
    """Whether an app row belongs to a project the caller left out, by name or registration ID."""
    names = {str(name).casefold() for name in exclude or ()}
    return bool(names & {str(row.get('project') or '').casefold(), str(row.get('project_key') or '').casefold()})


def catalog_entry(registry, device):
    from .device_inventory import catalog_devices
    entry = next((row for row in catalog_devices(registry.directory) if row['id'] == device), None)
    if entry is None:
        raise ValueError('Choose a device listed in Manager settings › Devices: ' + str(device) + ' is not.')
    return entry


def project_apps(registry, platform):
    """{registration ID: [app IDs it declares for a platform]}, as project_app_ids reads them."""
    from .device_inventory import project_app_ids
    names = {}
    for key, row in registry.read()['projects'].items():
        names.setdefault(row.get('name') or key, []).append(key)
    found = {}
    for app, name in project_app_ids(registry, platform).items():
        for key in names.get(name, ()):
            found.setdefault(key, []).append(app)
    return found


def kept_row(registry, entry, app, *, keys=None, runs=None, limit=20):
    """An app row for the newest package a passed run kept for this device, or None.

    For an app the device has no recorded build of: the same package ``send-build`` would
    send. Only runs that passed, or whose build passed and that missed only deliveries
    (history.progress ``build_passed``), count, newest first, at most ``limit`` per project; a
    package not signed for this device is passed over.
    """
    from .device_inventory import install_history
    platform, device = entry['platform'], entry['id']
    projects = registry.read()['projects']
    if keys is None:
        keys = [key for key, apps in project_apps(registry, platform).items() if app in apps]
    for key in keys:
        if key not in projects:
            continue
        try:
            history = (runs or _project_runs)(registry, key)
        except Exception:  # a broken registration only hides its own runs
            continue
        for row in history[:limit]:
            if row.get('retired') or not (row.get('status') == 'passed' or row.get('build_passed')
                                          or row.get('outcome') == 'install_pending'):
                continue
            for package in device_packages(row['path']):
                if package['app'] != app or package['platform'] != platform or signing_issue(package, device):
                    continue
                known = install_history(registry, only=key)
                used = next((item for item in known if item['app'] == app), known[0] if known else {})
                return dict(app=app, project=projects[key].get('name') or key, project_key=key, platform=platform,
                            installer=used.get('installer', 'manager'), latest_build=package, delivered=package,
                            build_status='kept_run', kept_run=str(Path(row['path']).parent))
    return None


def _project_runs(registry, key):
    from .bridge import ProjectBridge
    from .history import recent_runs
    from .test_storage import run_listing
    primary, extras, plan_required = run_listing(ProjectBridge(registry, key))
    return recent_runs(primary, 100, extra_directories=extras, plan_required=plan_required) if primary else []


def preset_apps(registry, entry, exclude=()):
    """App rows for apps not on the device yet whose project has a saved preset that lists the device."""
    from .run_fields import parse_multiselect_ids
    projects, rows = registry.read()['projects'], []
    declared = project_apps(registry, entry['platform'])
    for key, project in projects.items():
        if excluded(dict(project=project.get('name'), project_key=key), exclude):
            continue
        listed = False
        for choices in (project.get('presets') or {}).values():
            for value in (choices.get('run_overrides') or {}).values():
                try:
                    listed = listed or entry['id'] in parse_multiselect_ids(value)
                except (TypeError, ValueError):
                    continue
        if not listed:
            continue
        for app in declared.get(key, ()):
            row = kept_row(registry, entry, app, keys=[key])
            if row is not None:
                rows.append(dict(row, build_status='not_installed'))
    return rows


def rows_for(registry, device, apps=None, exclude=(), missing=None, new=False):
    """(device row, [app rows]) for the named apps on a device, or every one with a newer build.

    Apps of a project in ``exclude`` (its name or registration ID) are left out. A named app
    with no recorded build on the device comes from the newest passed run that kept a package
    for this device (``kept_row``); one with neither raises, unless ``missing`` is a list,
    which then receives it. ``new`` with every app (``apps`` None) adds apps not on the device
    yet whose project's presets list it (``preset_apps``).
    """
    from .device_inventory import (APPLE_SYSTEMS, apple_apps, device_builds, install_history,
                                   live_device_builds, project_app_ids, updatable)
    entry = catalog_entry(registry, device)
    installs = install_history(registry)
    recorded, observed = device_builds(installs, device), None
    if entry['platform'] in APPLE_SYSTEMS:
        try:
            identities = project_app_ids(registry, entry['platform'])
            for row in recorded:
                identities.setdefault(row['app'], row['project'])
            observed = apple_apps(device, identities)
        except Exception:  # asleep or away: the receipts still say what to send
            observed = None
    rows = [row for row in live_device_builds(recorded, observed, entry['platform'], installs)
            if not excluded(row, exclude)]
    if apps is None:
        chosen = [row for row in rows if updatable(row)]
        if new:
            present = {row['app'] for row in rows}
            chosen += [row for row in preset_apps(registry, entry, exclude) if row['app'] not in present]
        return entry, chosen
    found = {row['app']: row for row in rows if row.get('latest_build')}
    absent = []
    for app in dict.fromkeys(apps):
        if app not in found:
            kept = kept_row(registry, entry, app)
            if kept is not None and not excluded(kept, exclude):
                found[app] = kept
            else:
                absent.append(app)
    if absent and missing is None:
        raise ValueError('No recorded build to install for: ' + ', '.join(absent))
    if missing is not None:
        missing += absent
    return entry, [found[app] for app in dict.fromkeys(apps) if app in found]


def install(registry, device, apps=None, *, cancelled=None, event=None, run=None, exclude=(), opens=None,
            new=False):
    """Install the newest kept build of each app on a device, one after the other.

    ``apps`` None means every app on the device that has a newer build (``new`` adds apps not
    on it yet whose project's presets list it). ``exclude`` leaves out projects; ``opens``
    False never opens an app afterwards (None: the device catalog decides). A named app with
    no build to send is reported as failed and the others still go.
    Returns {device, status, results: [{app, project, status, detail, run}]}.
    """
    missing = []
    entry, rows = rows_for(registry, device, apps, exclude, missing=missing, new=new)
    outcome = _send(registry, entry, rows, OPERATION, cancelled=cancelled, event=event, run=run, opens=opens)
    if missing:
        outcome['results'] += [dict(app=app, project='', status='failed', run='', detail=(
            'No kept build of ' + app + ' for ' + entry['label'] + ': no install of it was recorded and no passed '
            'run kept a package signed for this device.')) for app in missing]
        outcome['status'] = 'failed'
    return outcome


def install_devices(registry, devices, apps=None, *, exclude=(), opens=None, wait_minutes=0, cancelled=None,
                    event=None, run=None, ready=None, clock=time.monotonic, poll_seconds=30, new=False):
    """``install`` on several devices, each in turn.

    With ``wait_minutes``, a device's installs start only once it is reachable and unlocked
    (``pending_installs.device_ready``, which only reads its state), in the order the devices
    come back, so one that is away never fails at once or holds up the others. A device still
    away at the end gets status ``pending`` and nothing installed. Returns
    {status, devices: [install() results]}.
    """
    from threading import Event
    from .pending_installs import device_ready
    cancelled, ready = cancelled or Event(), ready or device_ready
    entries = {device: catalog_entry(registry, device) for device in dict.fromkeys(devices)}
    left, done, deadline = list(entries), [], clock() + wait_minutes * 60
    while left and not cancelled.is_set():
        for device in list(left):
            if cancelled.is_set():
                break
            if wait_minutes and not ready(entries[device]['platform'], device):
                continue
            done.append(install(registry, device, apps, cancelled=cancelled, event=event, run=run,
                                exclude=exclude, opens=opens, new=new))
            left.remove(device)
        if not left or not wait_minutes or clock() + poll_seconds > deadline:
            break
        cancelled.wait(poll_seconds)
    for device in left:
        done.append(dict(device=device, label=entries[device]['label'], results=[],
                         status='cancelled' if cancelled.is_set() else 'pending',
                         detail='Stopped before this device was reached.' if cancelled.is_set() else
                         f"{entries[device]['label']} was not reachable and unlocked within {wait_minutes} minutes; "
                         'nothing was installed.'))
    statuses = {row['status'] for row in done}
    status = next((name for name in ('failed', 'cancelled', 'pending') if name in statuses), 'passed')
    return dict(status=status, devices=done)


def send_run(registry, key, result_path, device, sha256=None, *, cancelled=None, event=None, run=None):
    """Install the build one saved run made on a device, whether or not it has the app yet."""
    from .device_inventory import catalog_devices, install_history
    entry = next((row for row in catalog_devices(registry.directory) if row['id'] == device), None)
    if entry is None:
        raise ValueError('Choose a device listed in Manager settings › Devices.')
    path = Path(result_path)
    path = path if path.name == 'result.json' else path / 'result.json'
    packages = [row for row in device_packages(path) if row['platform'] == entry['platform']
                and sha256 in (None, row['sha256'])]
    if not packages:
        raise ValueError('This run kept no build for ' + entry['label'] + '.')
    if len(packages) > 1:
        raise ValueError('This run has several builds for ' + entry['label'] + '. Choose one with --sha256: '
                         + ', '.join(row['name'] + ' ' + row['sha256'] for row in packages))
    package, project = packages[0], registry.read()['projects'][key]
    # A project that installs with its own tool keeps using it.
    known = install_history(registry, only=key)
    used = next((row for row in known if row['app'] == package['app']), known[0] if known else {})
    row = dict(app=package['app'], project=project.get('name') or key, project_key=key, platform=entry['platform'],
               installer=used.get('installer', 'manager'), latest_build=package, delivered=package)
    return _send(registry, entry, [row], SEND, cancelled=cancelled, event=event, run=run)


def _send(registry, entry, rows, operation, *, cancelled, event, run, opens=None):
    from .bridge import ProjectBridge
    from .api import run_plan
    from .test_storage import prepare_writer, run_name
    run, device = run or run_plan, entry['id']
    waiting, results = [], []
    for row in rows:
        facts = dict(app=row['app'], project=row['project'])
        if row['app'] and activity.busy(device, row['app']):
            results.append(dict(facts, status='skipped', detail='This app is already being sent to ' + entry['label'] + '.'))
            continue
        waiting.append((row, facts, activity.Record(
            activity.TRANSFERS, state='queued', device=device, device_name=entry['label'], platform=entry['platform'],
            detail='', package='', size=0, version='', build='', operation_id='', request=True, **facts)))
    for row, facts, transfer in waiting:
        workspace = output = None
        stop = activity.Stop(transfer, cancelled)
        try:
            if stop.is_set():
                raise CannotInstall('Stopped before it started.')
            transfer.update(state='preparing')
            bridge = ProjectBridge(registry, row['project_key'])
            if row['installer'] == 'manager':
                plan = manager_plan(row, device, label=entry['label'], token=transfer.values['id'],
                                    opens=entry['opens'] if opens is None else opens, operation=operation)
                workspace = Path(plan.workspace)
            else:
                plan = project_plan(bridge, row, device)
            output = prepare_writer(bridge.root, bridge.checked_results_directory()) / run_name(operation)
            transfer.update(run=str(output))
            report = run(plan, output, confirmed=True, cancelled=stop.event, event=event)
            passed = report['status'] == 'passed'
            detail = '' if passed else run_failure(report)
            state = 'installed' if passed else 'failed'
        except Exception as error:  # one app's problem never stops the next one
            passed, state, detail = False, 'failed', activity_text(error)
        finally:
            stop.close()
        if not passed and stop.is_set():
            state, detail = 'cancelled', ('Cancelled before anything was sent.' if output is None else
                                          'Cancelled. The device keeps the build it had unless the copy had just finished.')
        if passed and workspace is not None:
            shutil.rmtree(workspace, ignore_errors=True)  # its receipt is kept with the run
        # When the installer wrote its own record, readers show that one instead (activity.transfers).
        transfer.close(keep=True, state=state, detail=detail)
        results.append(dict(facts, status=state, detail=detail, run=str(output) if output else ''))
    failed = any(row['status'] == 'failed' for row in results)
    stopped = any(row['status'] == 'cancelled' for row in results)
    return dict(device=device, label=entry['label'], status='failed' if failed else 'cancelled' if stopped else 'passed',
                results=results)


def activity_text(error):
    from .device_install import failure_text
    return failure_text(error)
