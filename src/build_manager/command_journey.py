# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Delivery journeys for command projects, declared in build-project.json.

A command project lists destinations that each name a build operation, the
artifact it delivers and a Manager provider:

    "journey": {
      "provider_interpreter": "{project}/.venv/bin/python",
      "destinations": {
        "ios-devices": {"provider": "ios-device", "build": "Build iOS Development App",
                        "artifact": "app-device.zip"},
        "testflight": {"provider": "testflight", "build": "Build TestFlight IPA", "artifact": "app.ipa"}
      }
    }

The project keeps its build commands, signing and destination settings. The
Manager plans one captured snapshot: the test route as the `host` validation
platform, each selected build operation once, then provider steps (device
installs, Firebase, Google Play, TestFlight) that depend on those gates.
"""
import json
from pathlib import Path
import re
import shutil
import sys

from .models import Phase, Plan
from .device_install import INSTALL_BUDGET, NOT_INSTALLED, UNLOCK_WAIT

DEVICE_INSTALL_BUDGET = INSTALL_BUDGET + UNLOCK_WAIT  # copies plus one wait for an unlock

MANAGER_SOURCE = Path(__file__).resolve().parents[1]
PROVIDERS = {
    'ios-device': dict(label='iPhone / iPad', category='Mobile dev devices', recipient_field='devices.ios',
                       device_platform='ios', testing_optional=True, approval_required=False,
                       description='Installs the prepared development app on each selected paired device.'),
    'tvos-device': dict(label='Apple TV', category='Apple TV', recipient_field='devices.tvos',
                        device_platform='tvos', testing_optional=True, approval_required=False,
                        description='Installs the prepared tvOS development app on each selected paired Apple TV.'),
    'android-device': dict(label='Android test devices', category='Mobile dev devices',
                           recipient_field='devices.android', device_platform='android', testing_optional=True,
                           approval_required=False,
                           description='Installs the prepared APK on each selected device; a signer mismatch stops the update.'),
    'firebase': dict(label='Firebase · Android testers', category='Mobile tester platforms', notes='firebase.release_notes',
                     description='Uploads the prepared APK to the configured Firebase tester group.'),
    'google-play': dict(label='Google Play · Android testers', category='Mobile tester platforms',
                        notes='google_play.release_notes',
                        description='Uploads the signed release bundle to the configured Play testing track.'),
    'testflight': dict(label='TestFlight · iOS testers', category='Mobile tester platforms', notes='testflight.what_to_test',
                       description='Uploads the App Store IPA to the configured TestFlight tester groups.'),
}
NOTES_LABELS = {'firebase.release_notes': 'Release notes for Firebase testers',
                'google_play.release_notes': 'Release notes for Google Play testers',
                'testflight.what_to_test': 'What to test (TestFlight)'}
RECIPIENT_LABELS = {'devices.ios': 'iOS devices', 'devices.tvos': 'Apple TV devices', 'devices.android': 'Android devices'}
DECLARED = {'provider', 'build', 'artifact', 'label', 'description', 'category', 'bundle_id', 'package_name'}


def derive(descriptor, operations, route):
    """Return (journey capability, run fields) from the declaration; idempotent."""
    declared = descriptor['journey']
    if not isinstance(declared, dict) or set(declared) - {'schema', 'provider_interpreter', 'destinations', 'platforms'}:
        raise ValueError('A command journey declares provider_interpreter and destinations.')
    if route is None:
        raise ValueError('A command journey needs a test_route for its validation platform.')
    interpreter = declared.get('provider_interpreter', '')
    if not isinstance(interpreter, str):
        raise ValueError('journey.provider_interpreter must be an interpreter path.')
    destinations = declared.get('destinations')
    if not isinstance(destinations, dict) or not destinations:
        raise ValueError('A command journey needs at least one destination.')
    result, fields = {}, {}
    for name, row in destinations.items():
        if not isinstance(row, dict) or row.get('provider') not in PROVIDERS:
            raise ValueError(f'{name}: choose a provider: ' + ', '.join(PROVIDERS) + '.')
        extra = set(row) - DECLARED - set(PROVIDERS[row['provider']]) - {'platforms'}
        if extra:
            raise ValueError(f'{name}: unsupported field(s) ' + ', '.join(sorted(extra)) + '.')
        if row.get('build') not in operations:
            raise ValueError(f'{name}: build must name a declared command operation.')
        artifacts = {path for step in operations[row['build']] for path in step.get('artifacts', [])}
        if row.get('artifact') not in artifacts:
            raise ValueError(f'{name}: artifact must be one the build operation declares.')
        defaults = PROVIDERS[row['provider']]
        merged = {key: value for key, value in defaults.items() if key != 'notes'}
        merged.update(row, platforms=['host'])
        result[name] = merged
        field = defaults.get('recipient_field') or defaults.get('notes')
        entry = fields.setdefault(field, dict(id=field, label=RECIPIENT_LABELS.get(field) or NOTES_LABELS[field],
                                              kind='multiselect' if field in RECIPIENT_LABELS else 'multiline',
                                              destinations=[]))
        entry['destinations'].append(name)
    journey = dict(schema=1, provider_interpreter=interpreter,
                   platforms={'host': dict(label='Project tests', operation=route['operation'], backend='Local')},
                   destinations=result)
    return journey, list(fields.values())


def _recipients(field, overrides, catalog):
    from .run_fields import parse_multiselect_ids
    from .device_catalog import read_device_labels
    devices = parse_multiselect_ids(overrides.get(field, '[]'))
    if not devices:
        raise ValueError('Choose at least one device for ' + RECIPIENT_LABELS[field] + '.')
    labels = read_device_labels(catalog) if catalog.is_file() else {}
    return {device: labels.get(device, device) for device in devices}


def _opens(catalog):
    """Devices whose app opens after an install ("open after install = yes" in the catalog)."""
    from .device_catalog import read_device_catalog
    return {key for key, value in read_device_catalog(catalog)[1].items() if value} if catalog.is_file() else set()


def _slug(text):
    return re.sub(r'[^A-Za-z0-9]+', '-', text).strip('-')[:40] or 'device'


def plan(root, descriptor, values, cancelled, *, output_root=None, profile=None):
    from dataclasses import replace
    from .command_project import command_phases, prepare_workspace, settings_identity
    from .apple_signing import run_choice
    from .command_settings import effective, environment as settings_environment
    intent = values.get('intent') or {}
    for key in ('pattern', 'suite', 'release_tag', 'build_override'):
        if values.get(key):
            raise ValueError('Command journeys run complete working-tree operations; remove ' + key + '.')
    if values.get('revision', 'working-tree') != 'working-tree':
        raise ValueError('Command journeys capture the working tree.')
    if any(backend != 'Local' for backend in (intent.get('backends') or {}).values()):
        raise ValueError('Command journeys run on this computer.')
    journey = descriptor['journey']
    selected = intent.get('destinations', [])
    testing = 'host' in intent.get('platforms', [])
    overrides = values.get('run_overrides') or {}
    run_choice(descriptor, None, overrides)  # A delivery is always signed.
    settings = effective(descriptor, profile)[0]
    catalog = Path(profile).parents[2] / 'devices' if profile else Path('/nonexistent')
    root = Path(root).resolve()
    workspace, snapshot, artifacts, identity = prepare_workspace(root, descriptor, output_root, cancelled)
    try:
        recipients, opens = {}, {}
        for name in selected:
            field = journey['destinations'][name].get('recipient_field')
            if field and field not in recipients:
                path = catalog / (journey['destinations'][name]['device_platform'] + '.ini')
                recipients[field] = _recipients(field, overrides, path)
                opens[field] = _opens(path)
        # The selected Apple TVs reach signing, so a profile that misses one is remade for it first.
        environment = settings_environment(descriptor, profile, devices={
            field.split('.')[1]: list(devices) for field, devices in recipients.items()})
        settings_identity(identity, environment)
        project_id = descriptor['project_id']
        build_lock = {'native-build:' + project_id: 1}
        # Builds can check signing coverage for exactly the selected recipients.
        build_environment = dict(environment, **{
            'BUILD_MANAGER_' + field.split('.')[1].upper() + '_DEVICES': json.dumps(list(devices))
            for field, devices in recipients.items()})
        phases, built = [], {}
        for name in selected:
            operation = journey['destinations'][name]['build']
            if operation in built:
                continue
            if 'command_storage' in descriptor:
                from .command_storage import check_fresh_scope
                check_fresh_scope(workspace, descriptor['command_storage'], operation)
            rows = command_phases(root, descriptor, operation, snapshot, artifacts, build_environment)
            clashes = {row.id for row in rows} & {phase.id for phase in phases}
            if clashes:
                raise ValueError('Build operations share step IDs: ' + ', '.join(sorted(clashes)) + '.')
            rows = [replace(row, resources=dict(row.resources, **build_lock), label=row.label or operation,
                            kind='build' if row.effect == 'build' else row.kind,
                            section='platforms') for row in rows]
            phases.extend(rows)
            built[operation] = [row.id for row in rows]
        python = journey['provider_interpreter'].replace('{project}', str(root)) or None
        manager = dict(PYTHONPATH=str(MANAGER_SOURCE), PYTHONHOME='', PYTHONUNBUFFERED='1')
        notes = workspace / 'notes'
        receipts = workspace / 'receipts'
        destinations = {}
        for name in selected:
            row = journey['destinations'][name]
            provider = row['provider']
            artifact = str(artifacts / row['artifact'])
            needs = tuple(built[row['build']])
            evidence = dict(platforms=['host'] if testing else [], steps=[])
            if row.get('testing_optional'):
                evidence['testing_optional'] = True
            if row.get('device_platform'):
                platform = row['device_platform']
                tool = (sys.executable, '-B', '-m', 'build_manager.device_install')
                expected = (('--bundle-id', row.get('bundle_id') or settings.get('testflight.bundle_id', ''))
                            if platform in ('ios', 'tvos') else
                            ('--package-name', row.get('package_name') or settings.get('firebase.package_name')
                             or settings.get('google_play.package_name', '')))
                expected = expected if expected[1] else ()
                evidence['recipients'] = {}
                for index, (device, label) in enumerate(recipients[row['recipient_field']].items(), 1):
                    suffix = f'{name}-{index}-{_slug(label)}'
                    ready = Phase('ready-' + suffix, (*tool, 'ready', platform, '--device', device), str(snapshot),
                                  timeout=90, dependencies=needs, environment=manager, effect='inspect',
                                  kind='connection', label='Connect to ' + label, section='delivery')
                    receipt = receipts / (suffix + '.json')
                    opening = ('--open',) if device in opens.get(row['recipient_field'], ()) else ()
                    # The budget leaves room to wait for a locked or sleeping device (device_install).
                    install = Phase('install-' + suffix, (*tool, 'install', platform, '--device', device, '--package',
                                    artifact, '--receipt', str(receipt), *expected, *opening,
                                    '--budget', str(DEVICE_INSTALL_BUDGET)), str(snapshot),
                                    timeout=DEVICE_INSTALL_BUDGET + 60, not_performed_exit_codes=(NOT_INSTALLED,),
                                    dependencies=(*needs, ready.id), environment=manager, effect='deploy',
                                    kind='device', approval_required=False, artifacts=(str(receipt),),
                                    resources={f'device:{platform}:{device}': 1}, label='Install on ' + label,
                                    section='delivery')
                    phases.extend((ready, install))
                    evidence['steps'].append(install.id)
                    evidence['recipients'][device] = dict(label=label, steps=[ready.id, install.id])
                evidence['identity'] = row['label'] + ': ' + ', '.join(recipients[row['recipient_field']].values())
            else:
                if not python:
                    raise ValueError('Declare journey.provider_interpreter for ' + row['label'] + '.')
                field = PROVIDERS[provider]['notes']
                notes.mkdir(exist_ok=True)
                note = notes / (field + '.txt')
                note.write_text(overrides.get(field, ''), encoding='utf-8')
                receipt = receipts / (name + '.json')
                needed = lambda *keys, label=row['label']: [settings.get(key) or _missing(label, key) for key in keys]
                prerequisites = needs
                if provider == 'firebase':
                    app, group = needed('firebase.app_id', 'firebase.group')
                    tools = Phase('firebase-cli', (python, '-B', '-m', 'build_manager.firebase_tools', 'install'),
                                  str(snapshot), timeout=900, environment=manager, effect='build', kind='build',
                                  label='Prepare the Firebase CLI', section='delivery')
                    phases.append(tools)
                    prerequisites = (*needs, tools.id)
                    argv = ('-m', 'build_manager.firebase', 'distribute', '--artifact', artifact, '--app', app,
                            '--group', group, '--notes-file', str(note), '--receipt', str(receipt),
                            *(('--project', settings['firebase.project_id']) if settings.get('firebase.project_id') else ()))
                    evidence['identity'] = f'Firebase app {app}, group {group}'
                elif provider == 'google-play':
                    package, track, account = needed('google_play.package_name', 'google_play.track',
                                                     'auth.google_play_reference')
                    argv = ('-m', 'build_manager.google_play', 'upload', '--package', package, '--aab', artifact,
                            '--notes-file', str(note), '--track', track,
                            '--service-account', str(Path(account).expanduser()))
                    evidence['identity'] = f'Google Play {package}, {track} track'
                else:
                    app, bundle, group, auth = needed('testflight.app_id', 'testflight.bundle_id',
                                                      'testflight.group_id', 'auth.testflight_reference')
                    external = settings.get('testflight.external_group', '').strip()
                    internal = settings.get('testflight.internal_group', '').strip()
                    argv = ('-m', 'build_manager.testflight', 'deliver', '--ipa', artifact, '--auth',
                            str(Path(auth).expanduser()), '--app-id', app, '--bundle-id', bundle, '--group-id', group,
                            '--notes-file', str(note), '--receipt', str(receipt),
                            *(('--external-group', external) if external else ()),
                            *(('--internal-group', internal) if internal else ()))
                    external = external or group
                    groups = f'groups {external} and {internal}' if internal else f'group {external}'
                    evidence['identity'] = f'App Store Connect app {app}, {groups}'
                upload = Phase('upload-' + name, (python, '-B', *argv), str(snapshot), timeout=3600,
                               dependencies=prerequisites, environment=manager, effect='upload', kind='distribution',
                               provider=provider, approval_required=False, label=row['label'], section='delivery',
                               artifacts=(str(receipt),) if provider != 'google-play' else ())
                phases.append(upload)
                evidence['steps'].append(upload.id)
            destinations[name] = evidence
        identity['run_overrides'] = overrides
        from .command_project import cache_slot
        from types import SimpleNamespace
        route_project = SimpleNamespace(descriptor=descriptor, root=root)
        checks = {}
        if not phases:
            # No destination left (all excluded): the project's tests alone, as validation.
            if not testing:
                raise ValueError('Choose a destination or the project tests.')
            from .test_route import gate_phases
            planned = set()
            gated, gates, _ = gate_phases(route_project, workspace, cancelled)
            if not gated:
                raise ValueError('The test route declares no suites to validate.')
            result = Plan(descriptor['name'], 'Validate', identity, gated, str(workspace), backend='Local',
                          effect='test', max_workers=4)
        else:
            result = Plan(descriptor['name'], 'Build and deliver', identity, tuple(phases), str(workspace), backend='Local',
                          effect='upload' if any(p.effect == 'upload' for p in phases) else 'deploy', max_workers=4,
                          **cache_slot(descriptor, list(built)))
        if testing and phases:
            from .test_route import with_gates
            planned = {phase.id for phase in result.phases}
            result, gates = with_gates(route_project, result, cancelled)
        if testing:
            # The route's worker limit still applies beside the deliveries' own parallelism.
            lane = 'test-route:' + project_id
            result = replace(result, source=dict(result.source, test_gates=gates),
                             capacities=dict(result.capacities, **{lane: descriptor['test_route'].get('max_workers', 1)}),
                             phases=tuple(phase if phase.id in planned else
                                          replace(phase, resources=dict(phase.resources, **{lane: 1}))
                                          for phase in result.phases))
            checks['host'] = [phase.id for phase in result.phases if phase.id not in planned and phase.kind == 'test']
        result = replace(result, journey=dict(
            schema=1, goal=intent.get('goal', 'deliver'), platforms=checks, destinations=destinations,
            executions={'host': dict(backend='Local', steps=[])} if testing else {}))
        return result
    except BaseException:
        shutil.rmtree(workspace, ignore_errors=True)
        raise


def _missing(label, key):
    raise ValueError(f'{label} needs the project setting {key}. Set it in Project settings.')
