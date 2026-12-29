# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Command-project delivery journeys and the Manager's shared delivery steps."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import device_install, testflight
from build_manager.firebase import FirebaseCLI
from build_manager.journeys import validate_plan

import test_test_route as fixtures

DEVICES = json.dumps(['00008160-001E79182260000A', '00008130-001C30122612001C'])
SETTINGS = {
    'testflight.app_id': '123', 'testflight.bundle_id': 'org.example.route', 'testflight.group_id': 'group-1',
    'testflight.external_group': 'Friends',
    'auth.testflight_reference': {'value': '/protected/testflight-auth.json', 'kind': 'reference'},
    'firebase.app_id': '1:1:android:ab', 'firebase.group': 'friends',
}


class CommandJourneyTests(unittest.TestCase):
    setUpClass = fixtures.TestRouteTests.__dict__['setUpClass']
    tearDownClass = fixtures.TestRouteTests.__dict__['tearDownClass']
    setUp = fixtures.TestRouteTests.setUp
    bridge = fixtures.TestRouteTests.bridge

    def descriptor(self, **destinations):
        data = dict(schema=1, adapter_api=1, project_id='org.example.route-commands', name='Route commands',
                    settings=SETTINGS, commands=dict(source=fixtures.SOURCE, operations={
                        'Build': [dict(id='compile', argv=[sys.executable, '-c', 'pass'], effect='build',
                                       artifacts=['app-device.zip', 'app.apk'])],
                        'Package': [dict(id='package', argv=[sys.executable, '-c', 'pass'], effect='build',
                                         artifacts=['app.ipa'])]}),
                    test_route={**fixtures.ROUTE, 'interpreters': {'project': '{project}/' + fixtures.PYTHON,
                                                                   'manager': '@manager'}, 'before': ['Build']},
                    test_suites=fixtures.SUITES,
                    journey=dict(provider_interpreter='{project}/.venv/bin/python', destinations=destinations or {
                        'ios-devices': dict(provider='ios-device', build='Build', artifact='app-device.zip'),
                        'firebase': dict(provider='firebase', build='Build', artifact='app.apk'),
                        'testflight': dict(provider='testflight', build='Package', artifact='app.ipa')}))
        (self.root / 'build-project.json').write_text(json.dumps(data))
        return data

    def test_declaration_derives_destinations_and_run_fields(self):
        self.descriptor()
        bridge = self.bridge()
        journey = bridge.descriptor['journey']
        self.assertEqual(journey['platforms'], {'host': dict(label='Project tests', operation='Test', backend='Local')})
        devices = journey['destinations']['ios-devices']
        self.assertEqual((devices['recipient_field'], devices['device_platform'], devices['testing_optional']),
                         ('devices.ios', 'ios', True))
        self.assertNotIn('testing_optional', journey['destinations']['testflight'])
        self.assertEqual({row['id']: row['kind'] for row in bridge.run_fields},
                         {'devices.ios': 'multiselect', 'firebase.release_notes': 'multiline',
                          'testflight.what_to_test': 'multiline'})
        self.assertTrue(bridge.supports_action('journey_plan'))

    def test_devices_open_after_install_only_when_the_catalog_says_yes(self):
        from build_manager.device_catalog import device_catalog_text
        self.descriptor()
        ids = json.loads(DEVICES)
        bridge = self.bridge()   # sets up the configuration folder
        devices = Path(self.registry.directory) / 'configuration' / 'devices'
        devices.mkdir(parents=True, exist_ok=True)
        (devices / 'ios.ini').write_text(device_catalog_text({ids[0]: 'Duo', ids[1]: 'Pro Max'}, {ids[1]: True}))
        plan = bridge.make_journey('deliver', [], ['ios-devices'], run_overrides={'devices.ios': DEVICES})
        phases = {p.id: p for p in plan.phases}
        steps = plan.journey['destinations']['ios-devices']['steps']
        self.assertEqual(['--open' in phases[step].argv for step in steps], [False, True])

    def test_apple_tv_is_a_separate_recipient_and_signing_input(self):
        self.descriptor(tv=dict(provider='tvos-device', build='Build', artifact='app-device.zip'))
        bridge = self.bridge()
        plan = bridge.make_journey('deliver', [], ['tv'], run_overrides={'devices.tvos': DEVICES})
        phases = {phase.id: phase for phase in plan.phases}
        installs = plan.journey['destinations']['tv']['steps']
        self.assertEqual(len(installs), 2)
        self.assertIn('tvos', phases[installs[0]].argv)
        self.assertNotIn('--open', phases[installs[0]].argv)
        self.assertEqual(json.loads(phases['compile'].environment['BUILD_MANAGER_TVOS_DEVICES']), json.loads(DEVICES))
        self.assertNotIn('BUILD_MANAGER_IOS_DEVICES', phases['compile'].environment)

    def test_invalid_declarations_are_refused(self):
        for row, message in ((dict(provider='ios-device', build='Build', artifact='missing.zip'), 'artifact'),
                             (dict(provider='ios-device', build='Missing', artifact='app.zip'), 'build'),
                             (dict(provider='store', build='Build', artifact='app.apk'), 'provider')):
            with self.subTest(message):
                self.descriptor(target=row)
                with self.assertRaisesRegex(ValueError, message):
                    self.bridge()

    def test_full_journey_gates_builds_once_then_delivers(self):
        self.descriptor()
        plan = self.bridge().make_journey('deliver', ['host'], ['ios-devices', 'firebase', 'testflight'],
                                          run_overrides={'devices.ios': DEVICES, 'testflight.what_to_test': 'Try it'})
        validate_plan(plan)
        phases = {p.id: p for p in plan.phases}
        self.assertEqual([p.id for p in plan.phases if p.effect == 'build' and p.id.startswith(('compile', 'package'))],
                         ['compile', 'package'])
        self.assertEqual(plan.journey['platforms']['host'], ['labels.smoke', 'labels', 'manager-checks'])
        installs = plan.journey['destinations']['ios-devices']['steps']
        self.assertEqual(len(installs), 2)
        install = phases[installs[0]]
        self.assertEqual((install.effect, install.approval_required), ('deploy', False))
        self.assertIn('--bundle-id', install.argv)
        # Room to wait for a locked or sleeping device, and an exit that proves nothing was installed.
        budget = int(install.argv[install.argv.index('--budget') + 1])
        self.assertEqual(budget, device_install.INSTALL_BUDGET + device_install.UNLOCK_WAIT)
        self.assertEqual(install.timeout, budget + 60)
        self.assertEqual(tuple(install.not_performed_exit_codes), (device_install.NOT_INSTALLED,))
        self.assertEqual(phases[install.dependencies[-1]].timeout, 90)  # Connecting still fails fast.
        self.assertEqual(install.environment['PYTHONPATH'], str(Path(device_install.__file__).parents[1]))
        self.assertEqual(json.loads(phases['compile'].environment['BUILD_MANAGER_IOS_DEVICES']), json.loads(DEVICES))
        upload = phases['upload-testflight']
        self.assertEqual((upload.provider, upload.approval_required), ('testflight', False))
        self.assertNotIn('--internal-group', upload.argv)
        notes = Path(upload.argv[upload.argv.index('--notes-file') + 1])
        self.assertEqual(notes.read_text(), 'Try it')
        self.assertIn('firebase-cli', phases['upload-firebase'].dependencies)
        self.assertEqual(plan.capacities, {'test-route:org.example.route-commands': 1})

    def test_validation_without_destinations_runs_the_project_tests_alone(self):
        # A delivery preset with every destination excluded becomes this plan.
        self.descriptor()
        plan = self.bridge().make_journey('validate', ['host'], [])
        validate_plan(plan)
        self.assertEqual((plan.operation, plan.effect, plan.journey['destinations']), ('Validate', 'test', {}))
        self.assertEqual(plan.journey['platforms']['host'], ['labels.smoke', 'labels', 'manager-checks'])
        self.assertFalse(any(phase.effect in ('build', 'deploy', 'upload') for phase in plan.phases))
        with self.assertRaisesRegex(ValueError, 'Choose|platform|destination'):
            self.bridge().make_journey('validate', [], [])

    def test_testflight_project_setting_names_both_recipients_in_the_plan(self):
        data = self.descriptor()
        data['settings'] = dict(SETTINGS, **{'testflight.internal_group': 'Internal QA'})
        (self.root / 'build-project.json').write_text(json.dumps(data))
        plan = self.bridge().make_journey('deliver', ['host'], ['testflight'])
        upload = next(phase for phase in plan.phases if phase.id == 'upload-testflight')
        self.assertEqual(upload.argv[upload.argv.index('--external-group') + 1], 'Friends')
        self.assertEqual(upload.argv[upload.argv.index('--internal-group') + 1], 'Internal QA')
        self.assertIn('Friends and Internal QA', plan.journey['destinations']['testflight']['identity'])

    def test_device_only_journey_skips_tests_and_requires_recipients(self):
        self.descriptor()
        bridge = self.bridge()
        plan = bridge.make_journey('deliver', [], ['ios-devices'], run_overrides={'devices.ios': DEVICES})
        self.assertEqual(plan.journey['platforms'], {})
        self.assertFalse(any(p.kind == 'test' for p in plan.phases))
        with self.assertRaisesRegex(ValueError, 'Choose at least one device'):
            bridge.make_journey('deliver', [], ['ios-devices'])
        with self.assertRaisesRegex(ValueError, 'test platform'):
            bridge.make_journey('deliver', [], ['testflight'])

    def test_operations_ignore_journey_run_fields(self):
        self.descriptor()
        plan = self.bridge().make_plan('Package', 'host', 'Local', run_overrides={'devices.ios': DEVICES})
        self.assertEqual([p.id for p in plan.phases], ['package'])

    def signed_choice(self):
        data = self.descriptor()
        data['apple_signing'] = dict(bundle_id='org.example.route', icloud=True, signed_choice=['Package'])
        (self.root / 'build-project.json').write_text(json.dumps(data))
        bridge = self.bridge()
        from build_manager import apple_signing
        for name, value in (('installed_profiles', []), ('authentication_key', [])):
            patch = mock.patch.object(apple_signing, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        return bridge

    def test_a_run_can_build_unsigned_and_the_step_and_review_both_say_so(self):
        bridge = self.signed_choice()
        self.assertEqual([row['id'] for row in bridge.run_fields][-2:], ['apple.signed', 'apple.icloud'])
        self.assertEqual(bridge.run_defaults()['apple.icloud'], 'on')
        plan = bridge.make_plan('Package', 'host', 'Local', run_overrides={'apple.signed': 'off', 'apple.icloud': 'on'})
        settings = json.loads(plan.phases[0].environment['BUILD_MANAGER_SETTINGS'])
        self.assertEqual((settings['apple.signed'], settings['apple.icloud_container']), (False, ''))
        # iCloud had no effect, so the record doesn't claim it was on.
        self.assertEqual(plan.source['run_overrides'], {'apple.signed': 'off'})
        with self.assertRaisesRegex(ValueError, 'only be turned off for Package'):
            bridge.make_plan('Build', 'host', 'Local', run_overrides={'apple.signed': 'off'})
        with self.assertRaisesRegex(ValueError, 'on or off'):
            bridge.make_plan('Package', 'host', 'Local', run_overrides={'apple.signed': 'maybe'})

    def test_a_delivery_is_always_signed(self):
        bridge = self.signed_choice()
        with self.assertRaisesRegex(ValueError, 'always signed'):
            bridge.make_journey('deliver', ['host'], ['testflight'], run_overrides={'apple.signed': 'off'})
        # A delivery preset may still remember the inputs from an earlier choice of work.
        from build_manager.api import ManagerAPI
        api = ManagerAPI(self.registry.directory)
        key = bridge.key
        api.save_preset('Ship', dict(goal='deliver', selected_platforms=['host'], selected_destinations=['testflight'],
                                     run_overrides={'apple.signed': 'off'}), project=key)
        with mock.patch('build_manager.bridge.ProjectBridge.make_journey', return_value='plan') as make:
            api.prepare_preset('Ship', project=key)
        self.assertNotIn('apple.signed', make.call_args.kwargs.get('run_overrides', {}))


class DeviceInstallTests(unittest.TestCase):
    def test_install_records_an_attempt_and_refuses_a_repeat(self):
        calls = []

        def fake(device, package, identity):
            calls.append('checked')
            yield dict(platform='android', packageName='org.example')
            calls.append('installed')
            yield dict(installed=dict(versionCode='7'))

        with TemporaryDirectory() as folder:
            package, receipt = Path(folder) / 'app.apk', Path(folder) / 'receipt.json'
            package.write_bytes(b'apk')
            with mock.patch.object(device_install, 'android_install', fake):
                record = device_install.install('android', 'f5f78ef1', package, receipt)
                self.assertEqual(calls, ['checked', 'installed'])
                self.assertEqual(json.loads(receipt.read_text())['status'], 'installed')
                self.assertEqual(record['installed'], dict(versionCode='7'))
                with self.assertRaisesRegex(ValueError, 'Reconcile'):
                    device_install.install('android', 'f5f78ef1', package, receipt)

    def test_install_opens_the_app_only_when_asked_and_survives_a_failed_open(self):
        def fake(device, package, identity, **options):
            yield dict(platform='ios', bundleIdentifier='org.example')
            yield dict(installed=dict(bundleIdentifier='org.example'))

        with TemporaryDirectory() as folder:
            package = Path(folder) / 'app.zip'
            package.write_bytes(b'zip')
            with mock.patch.object(device_install, 'ios_install', fake), \
                    mock.patch.object(device_install, 'ios_open') as opened:
                device_install.install('ios', 'DEVICE', package, Path(folder) / 'closed.json')
                opened.assert_not_called()
                device_install.install('ios', 'DEVICE', package, Path(folder) / 'open.json', open_app=True)
                opened.assert_called_once_with('DEVICE', 'org.example')
                opened.side_effect = RuntimeError('locked')
                record = device_install.install('ios', 'DEVICE', package, Path(folder) / 'locked.json', open_app=True)
                self.assertEqual(record['installed'], dict(bundleIdentifier='org.example'))

    def test_device_catalog_open_after_install(self):
        from build_manager.device_catalog import device_catalog_text, read_device_catalog
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'ios.ini'
            path.write_text('[devices]\nA1 = Old\n')   # older catalogs: every device stays closed
            self.assertEqual(read_device_catalog(path), ({'A1': 'Old'}, {'A1': False}))
            path.write_text(device_catalog_text({'A1': 'One', 'B2': 'Two'}, {'B2': True}))
            self.assertEqual(read_device_catalog(path), ({'A1': 'One', 'B2': 'Two'}, {'A1': False, 'B2': True}))
            self.assertIn('A1 = no', path.read_text())
            for body, message in (('[devices]\nA1 = One\n[open after install]\nZZ = yes\n', 'not in'),
                                  ('[devices]\nA1 = One\n[open after install]\nA1 = maybe\n', 'yes or no'),
                                  ('[devices]\nA1 = One\n[other]\nA1 = yes\n', 'Expected')):
                with self.subTest(message):
                    path.write_text(body)
                    with self.assertRaisesRegex(ValueError, message):
                        read_device_catalog(path)

    def test_failed_install_leaves_an_unknown_attempt(self):
        def failing(device, package, identity, **options):
            yield dict(platform='ios')
            raise RuntimeError('device went away')

        with TemporaryDirectory() as folder:
            package, receipt = Path(folder) / 'app.zip', Path(folder) / 'receipt.json'
            package.write_bytes(b'zip')
            with mock.patch.object(device_install, 'ios_install', failing):
                with self.assertRaises(RuntimeError):
                    device_install.install('ios', '00008160-001E79182260000A', package, receipt)
            attempt = json.loads((Path(folder) / 'receipt.attempt.json').read_text())
            self.assertEqual(attempt['status'], 'unknown')
            self.assertFalse(receipt.exists())

    def test_ios_identity_requires_profile_coverage(self):
        with TemporaryDirectory() as folder:
            app = Path(folder) / 'App.app'
            app.mkdir()
            import plistlib
            (app / 'Info.plist').write_bytes(plistlib.dumps(dict(
                CFBundleIdentifier='org.example', CFBundleShortVersionString='1.0', CFBundleVersion='3')))
            with mock.patch.object(device_install, 'provisioning', return_value=dict(ProvisionedDevices=['OTHER'])):
                with self.assertRaisesRegex(ValueError, 'does not include'):
                    device_install.ios_identity(app, 'DEVICE', 'org.example')
            with self.assertRaisesRegex(ValueError, 'bundle ID'):
                device_install.ios_identity(app, 'DEVICE', 'org.other')

    def test_device_ids_are_checked(self):
        with self.assertRaises(ValueError):
            device_install.checked_device('--malicious')


class FirebaseCommandTests(unittest.TestCase):
    def test_pinned_cli_prefix_reaches_every_command(self):
        cli = FirebaseCLI(['/tools/node', '/tools/firebase.js'], '/tmp')
        command = cli.distribution_command('app.apk', app_id='1:1:android:ab', group='friends', release_notes='n.txt')
        self.assertEqual(command[:3], ['/tools/node', '/tools/firebase.js', 'appdistribution:distribute'])
        self.assertEqual(FirebaseCLI('/usr/bin/firebase', '/tmp').prefix, ['/usr/bin/firebase'])


class TestFlightCommandTests(unittest.TestCase):
    def test_only_groups_of_the_expected_type_on_this_app_are_accepted(self):
        api = mock.Mock()
        external = {'id': 'friends', 'attributes': {'name': 'Friends', 'isInternalGroup': False}}
        internal = {'id': 'qa', 'attributes': {'name': 'Internal QA', 'isInternalGroup': True}}
        api.list.return_value = [external, internal]
        self.assertEqual(testflight.tester_groups(api, '123', 'friends', 'Internal QA'), (external, internal))
        api.list.assert_called_once_with('/v1/apps/123/betaGroups')
        with self.assertRaisesRegex(ValueError, 'external TestFlight group'):
            testflight.tester_groups(api, '123', 'qa', '')
        with self.assertRaisesRegex(ValueError, 'does not match'):
            testflight.tester_groups(api, '123', 'friends', '', external_group_name='A different group')
        with self.assertRaisesRegex(ValueError, 'internal TestFlight group'):
            testflight.tester_groups(api, '123', 'friends', 'Friends')

    def test_distribution_links_the_same_build_to_both_groups_once(self):
        api = mock.Mock()
        linked = {f'/v1/betaGroups/{group}/relationships/builds': [] for group in ('friends', 'qa')}

        def request(method, path, **kwargs):
            if path.endswith('/buildBetaDetail'):
                return {'data': {'attributes': {'externalBuildState': 'IN_BETA_TESTING'}}}
            if method == 'POST':
                linked[path].extend(kwargs['body']['data'])
            return {'data': list(linked[path])}

        api.request.side_effect = request
        for _ in range(2):
            testflight.distribute(api, 'build-1', 'friends', '', internal_group_id='qa')
        self.assertEqual(list(linked.values()), [[{'type': 'builds', 'id': 'build-1'}]] * 2)
        self.assertEqual([call.args[1] for call in api.request.call_args_list if call.args[0] == 'POST'], list(linked))

    def test_apple_refusing_an_internal_group_link_is_a_recorded_warning(self):
        api = mock.Mock()
        linked = {'/v1/betaGroups/friends/relationships/builds': []}

        def request(method, path, **kwargs):
            if path.endswith('/buildBetaDetail'):
                return {'data': {'attributes': {'externalBuildState': 'IN_BETA_TESTING'}}}
            if method == 'POST' and 'devs' in path:
                raise RuntimeError('App Store Connect HTTP 422: Cannot add internal group to a build.')
            if method == 'POST':
                linked[path].extend(kwargs['body']['data'])
            return {'data': list(linked.get(path, []))}

        api.request.side_effect = request
        result = testflight.distribute(api, 'build-1', 'friends', '', internal_group_id='devs')
        self.assertEqual(result['warnings'], ['Internal group not linked: App Store Connect HTTP 422: '
                                              'Cannot add internal group to a build.'])
        # The external group, or any other refusal, still fails the delivery.
        api.request.side_effect = lambda method, path, **kwargs: (_ for _ in ()).throw(
            RuntimeError('App Store Connect HTTP 422: Cannot add build.')) if method == 'POST' else {'data': []}
        with self.assertRaisesRegex(RuntimeError, 'Cannot add build'):
            testflight.distribute(api, 'build-2', 'friends', '', internal_group_id='devs')

    def test_an_internal_group_with_every_build_is_not_linked_again(self):
        external = {'id': 'friends', 'attributes': {'name': 'Friends', 'isInternalGroup': False}}
        internal = {'id': 'devs', 'attributes': {'name': 'Devs', 'isInternalGroup': True, 'hasAccessToAllBuilds': True}}
        api = mock.Mock()
        api.list.return_value = [external, internal]
        api.request.return_value = {'data': {'attributes': {'bundleId': 'io.example'}}}
        args = mock.Mock(app_id='123', bundle_id='io.example', group_id='friends', internal_group='Devs',
                         external_group='Friends', notes_file=None, wait_minutes=1)
        with TemporaryDirectory() as folder:
            args.receipt = Path(folder) / 'receipt.json'
            args.auth = str(Path(folder) / 'auth.json')
            Path(args.auth).write_text('{}')
            with mock.patch.object(testflight, 'AppStoreConnectClient', return_value=api), \
                 mock.patch.object(testflight, 'ipa_identity', return_value={'bundle_id': 'io.example', 'build': '7', 'version': '1.0'}), \
                 mock.patch.object(testflight, 'builds', return_value=[]), \
                 mock.patch.object(testflight, 'upload'), \
                 mock.patch.object(testflight, 'wait_for_processed_build', return_value={'id': 'build-7'}), \
                 mock.patch.object(testflight, 'distribute', return_value={'external_state': 'IN_BETA_TESTING'}) as distribute:
                testflight.deliver(args)
            self.assertIsNone(distribute.call_args.kwargs['internal_group_id'])
            self.assertEqual(json.loads(args.receipt.read_text())['groups'], ['Friends', 'Devs'])


if __name__ == '__main__':
    unittest.main()
