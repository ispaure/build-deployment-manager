# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Apple signing section: declaration, automatic profile choice, iCloud, private storage, build values."""
import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import apple_signing
from build_manager.command_settings import ENVIRONMENT, environment

UTC = datetime.timezone.utc
FUTURE, PAST = datetime.datetime(2099, 1, 1, tzinfo=UTC), datetime.datetime(2000, 1, 1, tzinfo=UTC)
APP = 'io.example.game'
CONTAINER = 'iCloud.' + APP
DESCRIPTOR = dict(apple_signing=dict(bundle_id=APP, icloud=True))


def profile(uuid, app_id, expires=FUTURE, containers=(), name=''):
    return dict(uuid=uuid, name=name or uuid, app_id=app_id, expires=expires, containers=list(containers),
                cloudkit=bool(containers), devices=1, all_devices=False)


WILD = profile('11111111-1111-1111-1111-111111111111', 'TEAM000001.*')
APP_CLOUD = profile('22222222-2222-2222-2222-222222222222', 'TEAM000001.' + APP, containers=[CONTAINER])
OLD = profile('33333333-3333-3333-3333-333333333333', 'TEAM000001.' + APP, PAST, [CONTAINER])
OTHER = profile('44444444-4444-4444-4444-444444444444', 'OTHERTEAM1.' + APP, containers=[CONTAINER])


def resolve(values, profiles):
    declared = apple_signing.spec(DESCRIPTOR)
    return apple_signing.resolve(declared, dict({'apple.team': 'TEAM000001'}, **values), profiles)


class SignedChoiceTests(unittest.TestCase):
    CHOICE = dict(apple_signing=dict(bundle_id=APP, icloud=True, signed_choice=['Mac']))

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'profile.json'
        apple_signing.save(self.CHOICE, self.path, {'apple.team': 'TEAM000001'})
        for name, value in (('installed_profiles', [APP_CLOUD]), ('connected_devices', []),
                            ('authentication_key', ['-key'])):
            patch = mock.patch.object(apple_signing, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)

    def settings(self, descriptor=None, **overrides):
        descriptor = descriptor or self.CHOICE
        chosen = apple_signing.run_choice(descriptor, 'Mac', {'apple.' + key: value for key, value in overrides.items()})
        return json.loads(environment(descriptor, self.path, **chosen)[ENVIRONMENT])

    def test_a_build_reads_what_the_run_chose(self):
        def read(**overrides):
            values = self.settings(**overrides)
            return values['apple.signed'], values['apple.icloud_container']
        self.assertEqual(read(), (True, CONTAINER))
        self.assertEqual(read(signed='on', icloud='on'), (True, CONTAINER))
        self.assertEqual(read(signed='on', icloud='off'), (True, ''))
        self.assertEqual(read(signed='off', icloud='on'), (False, ''))

    def test_an_unsigned_build_needs_no_profile_and_asks_xcode_for_nothing(self):
        apple_signing.installed_profiles.return_value = []
        with mock.patch.object(apple_signing, '_refreshed_resolution', side_effect=AssertionError):
            values = self.settings(signed='off')
        self.assertEqual((values['apple.problems'], values['apple.profile'], values['apple.entitlements']), ([], '', []))
        self.assertEqual(values['apple.team'], 'TEAM000001')
        from build_manager.buildkit import signing
        with self.assertRaisesRegex(signing.SigningError, 'unsigned'):
            signing.xcodebuild_arguments(signing.values(values))
        self.assertTrue(signing.values({})['signed'])

    def test_icloud_starts_from_the_project_setting_and_the_run_can_override_it(self):
        self.assertEqual(apple_signing.run_defaults(self.CHOICE, self.path), {'apple.icloud': 'on'})
        apple_signing.save(self.CHOICE, self.path, {'apple.icloud': False})
        self.assertEqual(apple_signing.run_defaults(self.CHOICE, self.path), {'apple.icloud': 'off'})
        self.assertEqual(self.settings()['apple.icloud_container'], '')
        self.assertEqual(self.settings(icloud='on')['apple.icloud_container'], CONTAINER)

    def test_a_project_without_a_container_builds_and_says_why_icloud_is_off(self):
        plain = dict(apple_signing=dict(bundle_id=APP, signed_choice=['Mac']))
        row = apple_signing.run_fields(plain)[1]
        self.assertEqual((row['default'], row['unavailable']), ('off', 'This project has no iCloud container.'))
        values = self.settings(plain, signed='on', icloud='on')
        self.assertEqual((values['apple.signed'], values['apple.icloud_container'], values['apple.problems']), (True, '', []))

    def test_only_listed_operations_offer_it_and_other_projects_see_no_change(self):
        self.assertEqual(apple_signing.run_fields(DESCRIPTOR), [])
        self.assertNotIn('apple.signed', self.settings(DESCRIPTOR))
        for operation in ('Phone', None):
            self.assertEqual(apple_signing.run_choice(self.CHOICE, operation, {'apple.signed': 'on'}), {})
            with self.assertRaisesRegex(ValueError, 'only be turned off for Mac'):
                apple_signing.run_choice(self.CHOICE, operation, {'apple.signed': 'off'})
        with self.assertRaisesRegex(ValueError, 'signed_choice'):
            apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, signed_choice='Mac')))


class DeclarationTests(unittest.TestCase):
    def test_container_defaults_to_one_per_app(self):
        self.assertEqual(apple_signing.spec(DESCRIPTOR)['container'], CONTAINER)
        custom = apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, icloud_container='iCloud.shared')))
        self.assertEqual(custom['container'], 'iCloud.shared')
        self.assertIsNone(apple_signing.spec({}))

    def test_rejects_malformed_declarations(self):
        for bad in (dict(), dict(bundle_id=APP, extra=1), dict(bundle_id='bad id'),
                    dict(bundle_id=APP, icloud='yes'), dict(bundle_id=APP, icloud_container='cloud.x')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                apple_signing.spec(dict(apple_signing=bad))


class ResolutionTests(unittest.TestCase):
    def test_automatic_prefers_the_app_profile_over_the_wildcard(self):
        result = resolve({}, [WILD, APP_CLOUD, OLD, OTHER])
        self.assertEqual((result['profile'], result['icloud_container'], result['problems']),
                         (APP_CLOUD['uuid'], CONTAINER, []))

    def test_pinning_the_wildcard_when_xcode_will_not_use_it_is_reported(self):
        result = resolve({'apple.profile': WILD['uuid']}, [WILD, APP_CLOUD])
        self.assertIn(APP_CLOUD['uuid'], ' '.join(result['problems']))

    def test_missing_container_is_reported_and_icloud_stays_off(self):
        result = resolve({}, [WILD])
        self.assertEqual(result['icloud_container'], '')
        self.assertIn(CONTAINER, ' '.join(result['problems']))
        self.assertEqual(resolve({'apple.icloud': False}, [WILD])['problems'], [])

    def test_missing_team_expired_and_foreign_profiles(self):
        self.assertTrue(resolve({'apple.team': ''}, [APP_CLOUD])['problems'])
        self.assertEqual(resolve({}, [OLD, OTHER])['profile'], '')
        self.assertTrue(resolve({'apple.profile': OLD['uuid']}, [OLD])['problems'])


class StorageTests(unittest.TestCase):
    def test_saves_beside_project_values_and_reaches_command_builds(self):
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[WILD, APP_CLOUD]), \
                mock.patch.object(apple_signing, 'connected_devices', return_value=[]):
            path = Path(directory) / 'profile.json'
            path.write_text(json.dumps(dict(schema=1, values={'ios.team': 'kept'})))
            apple_signing.save(DESCRIPTOR, path, {'apple.team': 'TEAM000001'})
            self.assertEqual(json.loads(path.read_text())['values'], {'ios.team': 'kept', 'apple.team': 'TEAM000001'})
            rows = apple_signing.rows(DESCRIPTOR, path)
            self.assertEqual(rows['apple.profile']['choices'], ['automatic', APP_CLOUD['uuid'], WILD['uuid']])
            self.assertIn(CONTAINER, rows['apple.status']['value'])
            settings = json.loads(environment(dict(DESCRIPTOR), path)[ENVIRONMENT])
            self.assertEqual((settings['apple.profile'], settings['apple.icloud_container']),
                             (APP_CLOUD['uuid'], CONTAINER))
            apple_signing.save(DESCRIPTOR, path, {'apple.icloud': True}, ['apple.team'])
            self.assertEqual(json.loads(path.read_text())['values'], {'ios.team': 'kept'})

    def test_rejects_unknown_fields_and_malformed_values(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'profile.json'
            for changes in ({'apple.other': 'x'}, {'apple.team': 'short'}, {'apple.profile': 'not-a-uuid'},
                            {'apple.icloud': 'yes'}):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    apple_signing.save(DESCRIPTOR, path, changes)
            with self.assertRaises(ValueError):
                apple_signing.save({}, path, {'apple.team': 'TEAM000001'})



def no_listed_devices(case):
    """Keep this Mac's own device list out of a test."""
    listed = mock.patch.object(apple_signing, 'listed_devices', return_value=[])
    case.addCleanup(listed.stop)
    return listed.start()


class ListedDeviceTests(unittest.TestCase):
    DUO, IPAD, AWAY = '00008160-001E79182260000A', '00008027-001511563611002E', '00008130-001C30122612001C'

    def setUp(self):
        apple_signing._refreshed.clear()
        no_listed_devices(self).return_value = [self.DUO, self.IPAD, self.AWAY]
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'profile.json'
        apple_signing.save(DESCRIPTOR, self.path, {'apple.team': 'TEAM000001'})
        self.covered = dict(APP_CLOUD, udids=[self.DUO.replace('-', '')])
        for name, options in (('legacy_devices', dict(return_value=[])),
                              ('installed_profiles', dict(side_effect=lambda: [self.covered])),
                              ('_cover_record', dict(return_value=Path(folder.name) / 'tried.json'))):
            patch = mock.patch.object(apple_signing, name, **options)
            patch.start()
            self.addCleanup(patch.stop)

    def build(self, reachable, refresh):
        with mock.patch.object(apple_signing, 'reachable_devices',
                               side_effect=lambda devices: [udid for udid in devices if udid in reachable]), \
                mock.patch.object(apple_signing, 'refresh', side_effect=refresh) as called:
            values = apple_signing.build_values(DESCRIPTOR, self.path, devices={'ios': [self.DUO]})
        return values, called

    def test_one_reachable_listed_device_refreshes_the_profile_for_all_of_them(self):
        def refresh(*_, **__):
            self.covered['udids'] = [udid.replace('-', '') for udid in (self.DUO, self.IPAD, self.AWAY)]
            return ''
        values, called = self.build([self.IPAD], refresh)
        self.assertEqual(values['problems'], [])
        self.assertEqual([call.args[3] for call in called.call_args_list], [(self.IPAD,)])
        self.assertEqual(self.build([self.IPAD], refresh)[1].call_count, 0)

    def test_a_device_that_is_away_or_refused_never_fails_the_build_and_is_not_retried_at_once(self):
        values, called = self.build([], lambda *_, **__: '')
        self.assertEqual((values['problems'], called.call_count), ([], 0))
        values, called = self.build([self.IPAD], lambda *_, **__: 'No account')
        self.assertEqual((values['problems'], called.call_count), ([], 1))
        values, called = self.build([self.IPAD], lambda *_, **__: 'No account')
        self.assertEqual((values['problems'], called.call_count), ([], 0))


class RefreshTests(unittest.TestCase):
    DUO, PHONE = '00008160-001E79182260000A', '00008130-001C30122612001C'

    def setUp(self):
        apple_signing._refreshed.clear()
        no_listed_devices(self)
        legacy = mock.patch.object(apple_signing, 'legacy_devices', return_value=[])
        legacy.start()
        self.addCleanup(legacy.stop)

    def test_an_old_device_missing_from_the_profile_is_explained_with_the_page_to_add_it(self):
        ipad = '6f2b0c1d9e8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c'
        covered = dict(APP_CLOUD, udids=[self.PHONE.replace('-', '')])
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'legacy_devices', return_value=[ipad]), \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[covered]), \
                mock.patch.object(apple_signing, 'connected_devices', side_effect=lambda legacy=None: [self.PHONE, *legacy]), \
                mock.patch.object(apple_signing, 'refresh', return_value='') as refresh:
            path = Path(directory) / 'profile.json'
            apple_signing.save(DESCRIPTOR, path, {'apple.team': 'TEAM000001'})
            values = apple_signing.build_values(DESCRIPTOR, path)
            refresh.assert_called_once_with(APP, 'TEAM000001', CONTAINER, [self.PHONE, ipad], entitlements=(),
                                            app_groups=(), platform='ios')
            self.assertEqual(len(values['problems']), 1)
            self.assertIn(ipad, values['problems'][0])
            self.assertIn(apple_signing.DEVICES_PAGE, values['problems'][0])
            covered['udids'].append(ipad.upper())
            apple_signing._refreshed.clear()
            self.assertEqual(apple_signing.build_values(DESCRIPTOR, path)['problems'], [])

    def test_a_connected_device_the_run_does_not_install_to_is_not_required(self):
        ipad = '6f2b0c1d9e8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c'
        covered = dict(APP_CLOUD, udids=[self.PHONE.replace('-', '')])
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'legacy_devices', return_value=[ipad]), \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[covered]), \
                mock.patch.object(apple_signing, 'connected_devices', side_effect=AssertionError('not a recipient')), \
                mock.patch.object(apple_signing, 'refresh', return_value='') as refresh:
            path = Path(directory) / 'profile.json'
            apple_signing.save(DESCRIPTOR, path, {'apple.team': 'TEAM000001'})
            # A Simulator-only run, and a run to the covered phone: the old iPad plugged in beside
            # them cannot be registered, yet it is no recipient, so neither run is held up by it.
            for devices in ({}, {'ios': []}, {'ios': [self.PHONE]}):
                with self.subTest(devices=devices):
                    self.assertEqual(apple_signing.build_values(DESCRIPTOR, path, devices=devices)['problems'], [])
            refresh.assert_not_called()
            # Chosen as a recipient, it is still explained with the page to add it.
            values = apple_signing.build_values(DESCRIPTOR, path, devices={'ios': [self.PHONE, ipad.upper()]})
            self.assertEqual(len(values['problems']), 1)
            self.assertIn(ipad, values['problems'][0])
            self.assertIn(apple_signing.DEVICES_PAGE, values['problems'][0])

    def test_a_run_installs_to_the_recipients_of_its_selected_destinations_only(self):
        descriptor = dict(DESCRIPTOR, journey=dict(destinations={
            'ios-device': dict(platforms=['ios'], recipient_field='devices.ios'),
            'tv-device': dict(platforms=['tvos'], recipient_field='devices.tvos'),
            'ios-simulator': dict(platforms=['ios'])}))
        overrides = {'devices.ios': json.dumps([self.PHONE]), 'devices.tvos': json.dumps(['tv-1'])}
        run_devices = apple_signing.run_devices
        self.assertEqual(run_devices(descriptor, dict(intent=dict(destinations=['ios-simulator']),
                                                      run_overrides=overrides)), {})
        self.assertEqual(run_devices(descriptor, dict(intent=dict(destinations=[]), run_overrides=overrides)), {})
        self.assertEqual(run_devices(descriptor, dict(intent=dict(destinations=['ios-device', 'ios-simulator']),
                                                      run_overrides=overrides)), {'ios': [self.PHONE]})
        self.assertEqual(run_devices(descriptor, dict(destinations=['tv-device'], run_overrides=overrides)),
                         {'tvos': ['tv-1']})
        # A request naming no destinations installs to whatever recipients it fills.
        self.assertEqual(run_devices(descriptor, dict(run_overrides=overrides)),
                         {'ios': [self.PHONE], 'tvos': ['tv-1']})
        self.assertEqual(run_devices(descriptor, {}), {})
        self.assertEqual(run_devices(DESCRIPTOR, dict(run_overrides=overrides)), {})

    def test_refresh_is_needed_for_an_uncovered_device_or_a_missing_container(self):
        declared = apple_signing.spec(DESCRIPTOR)
        covered = dict(APP_CLOUD, udids=[self.DUO.replace('-', '')])
        resolved = resolve({}, [covered])
        self.assertEqual(apple_signing.needs_refresh(declared, resolved, [self.DUO], [covered]), '')
        self.assertEqual(apple_signing.needs_refresh(declared, resolved, [self.DUO, self.PHONE], [covered]), 'devices')
        everyone = dict(covered, all_devices=True)
        self.assertEqual(apple_signing.needs_refresh(declared, resolved, [self.PHONE], [everyone]), '')
        bare = dict(APP_CLOUD, containers=[], cloudkit=False, udids=[self.DUO.replace('-', '')])
        self.assertEqual(apple_signing.needs_refresh(declared, resolve({}, [bare]), [self.DUO], [bare]), 'icloud')
        self.assertEqual(apple_signing.needs_refresh(declared, resolve({}, []), [], []), 'missing')

    def test_a_new_device_refreshes_once_and_a_failure_is_reported_then_not_retried_at_once(self):
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[APP_CLOUD]), \
                mock.patch.object(apple_signing, 'connected_devices', return_value=[self.PHONE]), \
                mock.patch.object(apple_signing, 'refresh', return_value='Sign in to Xcode.') as refresh:
            path = Path(directory) / 'profile.json'
            apple_signing.save(DESCRIPTOR, path, {'apple.team': 'TEAM000001'})
            first = apple_signing.build_values(DESCRIPTOR, path)
            refresh.assert_called_once_with(APP, 'TEAM000001', CONTAINER, [self.PHONE], entitlements=(),
                                            app_groups=(), platform='ios')
            self.assertEqual(first['problems'], ['Sign in to Xcode.'])
            apple_signing.build_values(DESCRIPTOR, path)
            refresh.assert_called_once()

    def test_declared_capabilities_must_be_in_the_profile(self):
        wide = 'com.apple.developer.kernel.extended-virtual-addressing'
        descriptor = dict(apple_signing=dict(bundle_id=APP, icloud=True, entitlements=[wide]))
        declared = apple_signing.spec(descriptor)
        self.assertEqual(declared['entitlements'], (wide,))
        plain = dict(APP_CLOUD, udids=[], flags=[])
        resolved = apple_signing.resolve(declared, {'apple.team': 'TEAM000001'}, [plain])
        self.assertIn(wide, resolved['problems'][0])
        self.assertEqual(apple_signing.needs_refresh(declared, resolved, [], [plain]), 'capabilities')
        able = dict(plain, flags=[wide])
        resolved = apple_signing.resolve(declared, {'apple.team': 'TEAM000001'}, [able])
        self.assertEqual((resolved['problems'], apple_signing.needs_refresh(declared, resolved, [], [able])), ([], ''))
        with self.assertRaises(ValueError):
            apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, entitlements=['get-task-allow'])))

    def test_capabilities_are_project_switches_defaulted_by_the_declaration(self):
        wide = 'com.apple.developer.kernel.extended-virtual-addressing'
        more = 'com.apple.developer.kernel.increased-memory-limit'
        other = 'com.apple.developer.game-center'
        descriptor = dict(apple_signing=dict(bundle_id=APP, icloud=True, entitlements=[wide, other]))
        able = dict(APP_CLOUD, udids=[], flags=[wide, more, other])
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[able]), \
                mock.patch.object(apple_signing, 'connected_devices', return_value=[]):
            path = Path(directory) / 'profile.json'
            apple_signing.save(descriptor, path, {'apple.team': 'TEAM000001'})
            rows = apple_signing.rows(descriptor, path)
            self.assertEqual((rows['apple.extended_addressing']['value'], rows['apple.increased_memory']['value']),
                             (True, False))
            self.assertEqual(rows['apple.extended_addressing']['section'], apple_signing.SECTION)
            self.assertEqual(apple_signing.build_values(descriptor, path)['entitlements'], [wide, other])
            apple_signing.save(descriptor, path, {'apple.extended_addressing': False, 'apple.increased_memory': True})
            self.assertEqual(apple_signing.build_values(descriptor, path)['entitlements'], [more, other])
            settings = json.loads(environment(dict(descriptor), path)[ENVIRONMENT])
            self.assertEqual(settings['apple.entitlements'], [more, other])
            with self.assertRaises(ValueError):
                apple_signing.save(descriptor, path, {'apple.increased_memory': 'yes'})

    def test_builds_get_the_teams_stored_api_key_for_xcodebuild(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(apple_signing.authentication_key('TEAM000001', root), [])
            key = root / 'AuthKey_ABC.p8'
            key.write_text('not a real key')
            folder = root / 'credentials' / 'app-store-connect' / 'TEAM000001'
            folder.mkdir(parents=True)
            (folder / 'testflight-auth.json').write_text(json.dumps(
                dict(key_path=str(key), key_id='ABC', issuer_id='issuer-1')))
            expected = ['-authenticationKeyPath', str(key), '-authenticationKeyID', 'ABC',
                        '-authenticationKeyIssuerID', 'issuer-1']
            self.assertEqual(apple_signing.authentication_key('TEAM000001', root), expected)
            # One stored account serves any team name; with none matching and several, nothing.
            self.assertEqual(apple_signing.authentication_key('OTHERTEAM1', root), expected)
            (root / 'credentials' / 'app-store-connect' / 'Second').mkdir()
            (root / 'credentials' / 'app-store-connect' / 'Second' / 'testflight-auth.json').write_text('{}')
            self.assertEqual(apple_signing.authentication_key('OTHERTEAM1', root), [])
            key.unlink()
            self.assertEqual(apple_signing.authentication_key('TEAM000001', root), [])
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[APP_CLOUD]), \
                mock.patch.object(apple_signing, 'connected_devices', return_value=[]), \
                mock.patch.object(apple_signing, 'authentication_key', return_value=['-authenticationKeyID', 'K']):
            path = Path(directory) / 'profile.json'
            apple_signing.save(DESCRIPTOR, path, {'apple.team': 'TEAM000001'})
            settings = json.loads(environment(dict(DESCRIPTOR), path)[ENVIRONMENT])
            self.assertEqual(settings['apple.xcodebuild_authentication'], ['-authenticationKeyID', 'K'])

    def test_a_pinned_profile_is_never_refreshed(self):
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[APP_CLOUD]), \
                mock.patch.object(apple_signing, 'connected_devices', return_value=[self.PHONE]), \
                mock.patch.object(apple_signing, 'refresh') as refresh:
            path = Path(directory) / 'profile.json'
            apple_signing.save(DESCRIPTOR, path, {'apple.team': 'TEAM000001', 'apple.profile': APP_CLOUD['uuid']})
            apple_signing.build_values(DESCRIPTOR, path)
            refresh.assert_not_called()


GROUP = 'group.' + APP
WIDGET = APP + '.widget'
WATCH = APP + '.watchkitapp'
TARGETS = dict(apple_signing=dict(bundle_id=APP, app_groups=[GROUP], targets=[
    dict(name='widget', bundle_id=WIDGET, app_groups=[GROUP]),
    dict(name='watch', bundle_id=WATCH, platform='watchos')]))


class TargetTests(unittest.TestCase):
    PHONE = '00008130-001C30122612001C'

    def setUp(self):
        apple_signing._refreshed.clear()
        legacy = mock.patch.object(apple_signing, 'legacy_devices', return_value=[])
        legacy.start()
        self.addCleanup(legacy.stop)

    def test_targets_and_groups_are_validated(self):
        declared = apple_signing.spec(TARGETS)
        self.assertEqual([row['name'] for row in declared['targets']], ['widget', 'watch'])
        self.assertEqual(declared['targets'][1]['platform'], 'watchos')
        self.assertEqual(declared['app_groups'], (GROUP,))
        for bad in (dict(targets=[dict(name='widget')]),
                    dict(targets=[dict(name='widget', bundle_id='io.other.widget')]),
                    dict(targets=[dict(name='w', bundle_id=WIDGET), dict(name='w', bundle_id=WATCH)]),
                    dict(targets=[dict(name='w', bundle_id=WIDGET, platform='macos')]),
                    dict(app_groups=['io.example.shared']),
                    dict(keychain_groups=['TEAM bad'])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, **bad)))

    def test_profile_kinds_and_groups_are_read(self):
        base = dict(UUID='x', Entitlements={'application-identifier': 'TEAM000001.' + APP,
                                            apple_signing.APP_GROUPS: [GROUP]}, TeamIdentifier=['TEAM000001'])
        development = apple_signing.describe('x', dict(base, ProvisionedDevices=['A'],
            Entitlements=dict(base['Entitlements'], **{'get-task-allow': True})))
        self.assertEqual((development['kind'], development['app_groups'], development['team']),
                         ('development', [GROUP], 'TEAM000001'))
        self.assertEqual(apple_signing.describe('x', base)['kind'], 'app-store')
        self.assertEqual(apple_signing.describe('x', dict(base, ProvisionedDevices=['A']))['kind'], 'ad-hoc')
        self.assertEqual(apple_signing.describe('x', dict(base, ProvisionsAllDevices=True))['kind'], 'enterprise')

    def test_a_distribution_profile_never_signs_a_development_build(self):
        store = dict(APP_CLOUD, uuid='55555555-5555-5555-5555-555555555555', kind='app-store')
        self.assertEqual(resolve({}, [store])['profile'], '')
        declared = apple_signing.spec(DESCRIPTOR)
        self.assertEqual(apple_signing.distribution_profiles(declared, 'TEAM000001', [store, APP_CLOUD]),
                         {APP: store['uuid']})

    def test_the_app_store_profile_that_grants_the_declared_capabilities_wins(self):
        declared = apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, app_groups=[GROUP],
                                                              entitlements=['com.apple.developer.networking.wifi-info'])))
        store = dict(APP_CLOUD, kind='app-store', app_groups=[], flags=[])
        xcode = dict(store, uuid='aaaaaaaa-0000-0000-0000-000000000001', created=datetime.datetime(2026, 10, 20))
        made = dict(store, uuid='aaaaaaaa-0000-0000-0000-000000000002', app_groups=[GROUP],
                    flags=['com.apple.developer.networking.wifi-info'], created=datetime.datetime(2026, 10, 1))
        older = dict(made, uuid='aaaaaaaa-0000-0000-0000-000000000003', created=datetime.datetime(2026, 9, 1))
        self.assertEqual(apple_signing.app_store_profile(declared, 'TEAM000001', [xcode, older, made]), made['uuid'])
        self.assertEqual(apple_signing.app_store_profile(declared, 'TEAM000001', [xcode]), xcode['uuid'])
        # Two store profiles for one bundle where the older lacks the capabilities: the newer wins.
        stale = dict(xcode, uuid='aaaaaaaa-0000-0000-0000-000000000004', created=datetime.datetime(2026, 8, 1))
        self.assertEqual(apple_signing.app_store_profile(declared, 'TEAM000001', [stale, made]), made['uuid'])

    def test_a_development_profile_that_grants_the_declared_capabilities_wins(self):
        declared = apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, app_groups=[GROUP])))
        bare = dict(APP_CLOUD, app_groups=[], created=datetime.datetime(2026, 12, 1))
        granted = dict(APP_CLOUD, uuid='aaaaaaaa-0000-0000-0000-000000000005', app_groups=[GROUP],
                       created=datetime.datetime(2026, 1, 1))
        values = {'apple.team': 'TEAM000001', 'apple.profile': 'automatic'}
        resolved = apple_signing.resolve(declared, values, [bare, granted])
        self.assertEqual((resolved['profile'], resolved['problems']), (granted['uuid'], []))
        keychain = apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, keychain_groups=['shared'])))
        self.assertFalse(apple_signing.fits(dict(bare, keychain_groups=['TEAM000001.' + APP]), keychain, 'TEAM000001'))
        self.assertTrue(apple_signing.fits(dict(bare, keychain_groups=['TEAM000001.*']), keychain, 'TEAM000001'))

    def test_a_profile_without_the_app_group_is_a_problem_and_needs_a_refresh(self):
        declared = apple_signing.spec(TARGETS)
        values = {'apple.team': 'TEAM000001'}
        bare = dict(APP_CLOUD, udids=[])
        result = apple_signing.resolve(declared, values, [bare])
        self.assertIn(GROUP, ' '.join(result['problems']))
        self.assertEqual(apple_signing.needs_refresh(declared, result, [], [bare]), 'capabilities')
        grouped = dict(bare, app_groups=[GROUP])
        self.assertEqual(apple_signing.resolve(declared, values, [grouped])['problems'], [])

    def test_each_target_is_resolved_and_refreshed_for_its_platform(self):
        app = dict(APP_CLOUD, udids=[self.PHONE.replace('-', '')], app_groups=[GROUP])
        widget = profile('66666666-6666-6666-6666-666666666666', 'TEAM000001.' + WIDGET)
        widget.update(udids=[], app_groups=[])
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[app, widget]), \
                mock.patch.object(apple_signing, 'connected_devices', return_value=[self.PHONE]), \
                mock.patch.object(apple_signing, 'refresh', return_value='') as refresh:
            path = Path(directory) / 'profile.json'
            apple_signing.save(TARGETS, path, {'apple.team': 'TEAM000001'})
            values = apple_signing.build_values(TARGETS, path)
        calls = {call.args[0]: call.kwargs for call in refresh.call_args_list}
        self.assertEqual(set(calls), {WIDGET, WATCH})
        self.assertEqual((calls[WIDGET]['platform'], calls[WIDGET]['app_groups']), ('ios', (GROUP,)))
        self.assertEqual(calls[WATCH]['platform'], 'watchos')
        self.assertEqual([call.args[3] for call in refresh.call_args_list if call.args[0] == WATCH], [[]])
        rows = {row['name']: row for row in values['targets']}
        self.assertEqual(rows['widget']['profile'], widget['uuid'])
        self.assertEqual(rows['watch']['profile'], '')
        self.assertTrue(any(problem.startswith('watch: ') for problem in values['problems']))
        self.assertTrue(any(problem.startswith('widget: ') and GROUP in problem for problem in values['problems']))
        self.assertEqual(values['app_groups'], [GROUP])

    def test_the_watch_seed_builds_a_watch_app(self):
        seed = apple_signing.SEED_PROJECT % dict(team='TEAM000001', bundle_id=WATCH,
                                                 **apple_signing.SEED_PLATFORMS['watchos'])
        self.assertIn('SDKROOT = watchos', seed)
        self.assertIn('TARGETED_DEVICE_FAMILY = "4"', seed)
        self.assertIn('WATCHOS_DEPLOYMENT_TARGET', seed)
        self.assertNotIn('iphoneos', seed)


TV = dict(apple_signing=dict(bundle_id=APP, targets=[dict(name='tv', bundle_id=APP, platform='tvos'),
                                                     dict(name='shelf', bundle_id=APP + '.topshelf', platform='tvos')]))


class TvTests(unittest.TestCase):
    def setUp(self):
        no_listed_devices(self)
        apple_signing._refreshed.clear()
        for name in ('legacy_devices', 'connected_devices'):
            patcher = mock.patch.object(apple_signing, name, return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_tvos_target_may_share_the_apps_bundle_id_but_not_its_platform(self):
        declared = apple_signing.spec(TV)
        self.assertEqual([(row['name'], row['platform']) for row in declared['targets']],
                         [('tv', 'tvos'), ('shelf', 'tvos')])
        self.assertEqual(apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, platform='tvos')))['platform'],
                         'tvos')
        for bad in (dict(targets=[dict(name='again', bundle_id=APP)]),
                    dict(targets=[dict(name='a', bundle_id=APP, platform='tvos'),
                                  dict(name='b', bundle_id=APP, platform='tvos')]),
                    dict(platform='tvos', targets=[dict(name='w', bundle_id=WATCH, platform='watchos')]),
                    dict(platform='watchos')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                apple_signing.spec(dict(apple_signing=dict(bundle_id=APP, **bad)))

    def test_each_platform_uses_only_profiles_made_for_it(self):
        ios = dict(APP_CLOUD, platforms=['iOS', 'xrOS'])
        tv = dict(profile('77777777-7777-7777-7777-777777777777', 'TEAM000001.' + APP), platforms=['tvOS'])
        tv_store = dict(tv, uuid='88888888-8888-8888-8888-888888888888', kind='app-store')
        ios_store = dict(ios, uuid='99999999-9999-9999-9999-999999999999', kind='app-store')
        declared = apple_signing.spec(TV)
        target = declared['targets'][0]
        values = {'apple.team': 'TEAM000001', 'apple.profile': 'automatic'}
        self.assertEqual(apple_signing.resolve(declared, values, [tv, ios])['profile'], ios['uuid'])
        self.assertEqual(apple_signing.resolve(target, values, [tv, ios])['profile'], tv['uuid'])
        self.assertIn('tvOS development profile', ' '.join(apple_signing.resolve(target, values, [ios])['problems']))
        profiles = [ios, tv, ios_store, tv_store]
        self.assertEqual(apple_signing.app_store_profile(target, 'TEAM000001', profiles), tv_store['uuid'])
        self.assertEqual(apple_signing.distribution_profiles(declared, 'TEAM000001', profiles), {APP: ios_store['uuid']})
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=profiles), \
                mock.patch.object(apple_signing, 'refresh', return_value='') as refresh:
            path = Path(directory) / 'profile.json'
            apple_signing.save(TV, path, {'apple.team': 'TEAM000001'})
            built = apple_signing.build_values(TV, path)
        rows = {row['name']: row for row in built['targets']}
        self.assertEqual((built['platform'], built['distribution_profile']), ('ios', ios_store['uuid']))
        self.assertEqual((rows['tv']['profile'], rows['tv']['distribution_profile']), (tv['uuid'], tv_store['uuid']))
        self.assertEqual([(call.args[0], call.kwargs['platform'], call.args[3]) for call in refresh.call_args_list],
                         [(APP + '.topshelf', 'tvos', [])])

    def test_an_exact_tvos_profile_never_beats_the_ios_wildcard(self):
        # An exact app ID ranks before a wildcard, so without the platform filter the tvOS
        # "Team Provisioning Profile: <app>" would sign the iOS app that shares its bundle ID.
        wildcard = dict(WILD, platforms=['iOS', 'xrOS', 'visionOS'])
        tv = dict(profile('77777777-7777-7777-7777-777777777777', 'TEAM000001.' + APP), platforms=['tvOS'])
        values = {'apple.team': 'TEAM000001', 'apple.profile': 'automatic'}
        for descriptor in (TV, dict(apple_signing=dict(bundle_id=APP))):
            declared = apple_signing.spec(descriptor)
            with self.subTest(targets=len(declared['targets'])):
                self.assertEqual(apple_signing.resolve(declared, values, [tv, wildcard])['profile'], wildcard['uuid'])
        target = apple_signing.spec(TV)['targets'][0]
        self.assertEqual(apple_signing.resolve(target, values, [tv, wildcard])['profile'], tv['uuid'])
        pinned = dict(values, **{'apple.profile': tv['uuid']})
        self.assertIn('not for this app', ' '.join(apple_signing.resolve(apple_signing.spec(TV), pinned,
                                                                       [tv, wildcard])['problems']))

    TV_UDID = '0000000000000000000000000000000000000a7c'

    def test_a_selected_apple_tv_the_profile_misses_is_registered_by_a_refresh(self):
        tv = dict(profile('77777777-7777-7777-7777-777777777777', 'TEAM000001.' + APP), platforms=['tvOS'], udids=[])
        shelf = dict(profile('66666666-6666-6666-6666-666666666666', 'TEAM000001.' + APP + '.topshelf'),
                     platforms=['tvOS'], udids=[self.TV_UDID.upper()])
        ios = dict(APP_CLOUD, platforms=['iOS'], udids=[])
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles', return_value=[ios, tv, shelf]), \
                mock.patch.object(apple_signing, 'connected_devices', side_effect=AssertionError('not a recipient')), \
                mock.patch.object(apple_signing, 'refresh', return_value='') as refresh:
            path = Path(directory) / 'profile.json'
            apple_signing.save(TV, path, {'apple.team': 'TEAM000001'})
            apple_signing.build_values(TV, path, devices={'tvos': [self.TV_UDID], 'ios': ['00008130-0000000000000001']})
        # The iOS app follows the selected iPhones, never the Apple TVs; the tvOS app's profile misses
        # the selected Apple TV, so it is remade by building to it; the top shelf's already covers it.
        self.assertEqual([(call.args[0], call.kwargs['platform'], call.args[3]) for call in refresh.call_args_list],
                         [(APP, 'ios', ['00008130-0000000000000001']), (APP, 'tvos', [self.TV_UDID])])
        apple_signing._refreshed.clear()
        with TemporaryDirectory() as directory, \
                mock.patch.object(apple_signing, 'installed_profiles',
                                  return_value=[dict(ios, udids=['000081300000000000000001']), tv, shelf]), \
                mock.patch.object(apple_signing, 'refresh', return_value='') as refresh:
            path = Path(directory) / 'profile.json'
            apple_signing.save(TV, path, {'apple.team': 'TEAM000001'})
            apple_signing.build_values(TV, path, devices={'tvos': [self.TV_UDID], 'ios': ['00008130-0000000000000001']})
        self.assertEqual([(call.args[0], call.kwargs['platform'], call.args[3]) for call in refresh.call_args_list],
                         [(APP, 'tvos', [self.TV_UDID])])

    def test_the_run_passes_its_selected_apple_tvs_to_signing(self):
        with mock.patch.object(apple_signing, 'build_values', return_value=None) as build_values:
            environment(dict(), Path('/nonexistent/profile.json'), devices={'tvos': [self.TV_UDID]})
        self.assertEqual(build_values.call_args.kwargs['devices'], {'tvos': [self.TV_UDID]})

    def test_a_refresh_builds_to_each_ios_or_tvos_device_and_watchos_to_the_generic_destination(self):
        ran = []

        def run(argv, **options):
            ran.append(argv[argv.index('-destination') + 1])
            return mock.Mock(returncode=0, stdout='', stderr='')
        with mock.patch.object(apple_signing.sys, 'platform', 'darwin'), \
                mock.patch.object(apple_signing, 'authentication_key', return_value=[]), \
                mock.patch.object(apple_signing.subprocess, 'run', side_effect=run):
            for platform, devices in (('tvos', [self.TV_UDID]), ('ios', ['A', 'B']), ('watchos', ['A']),
                                      ('tvos', [])):
                self.assertEqual(apple_signing.refresh(APP, 'TEAM000001', devices=devices, platform=platform), '')
        self.assertEqual(ran, ['id=' + self.TV_UDID, 'id=A', 'id=B', 'generic/platform=watchOS',
                               'generic/platform=tvOS'])

    def test_the_tvos_seed_builds_a_tv_app(self):
        seed = apple_signing.SEED_PROJECT % dict(team='TEAM000001', bundle_id=APP, **apple_signing.SEED_PLATFORMS['tvos'])
        self.assertIn('SDKROOT = appletvos', seed)
        self.assertIn('TARGETED_DEVICE_FAMILY = "3"', seed)
        self.assertIn('TVOS_DEPLOYMENT_TARGET', seed)


class GeneralSettingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        general = mock.patch.dict('os.environ', {apple_signing.GENERAL_ENVIRONMENT: str(self.root / 'general.json')})
        general.start()
        self.addCleanup(general.stop)
        apple_signing._refreshed.clear()
        for name in ('legacy_devices', 'connected_devices'):
            patcher = mock.patch.object(apple_signing, name, return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_project_without_its_own_team_inherits_the_general_one(self):
        project = self.root / 'project/profile.json'
        with mock.patch.object(apple_signing, 'installed_profiles', return_value=[APP_CLOUD]), \
                mock.patch.object(apple_signing, 'refresh', return_value=''):
            self.assertEqual(apple_signing.build_values(DESCRIPTOR, project)['origins']['team'], 'default')
            apple_signing.save_general(team='TEAM000001', style='automatic')
            values = apple_signing.build_values(DESCRIPTOR, project)
            self.assertEqual((values['team'], values['profile'], values['problems']),
                             ('TEAM000001', APP_CLOUD['uuid'], []))
            self.assertEqual(values['origins'], dict(team='general', profile='general'))
            rows = apple_signing.rows(DESCRIPTOR, project, [APP_CLOUD])
            self.assertEqual((rows['apple.team']['value'], rows['apple.team']['origin']),
                             ('TEAM000001', 'Manager general setting'))
            apple_signing.save(DESCRIPTOR, project, {'apple.team': 'OTHERTEAM1'})
            self.assertEqual(apple_signing.build_values(DESCRIPTOR, project)['origins']['team'], 'project')
            rows = apple_signing.rows(DESCRIPTOR, project, [])
            self.assertEqual(rows['apple.team']['reset'], dict(value='TEAM000001', origin='Manager general setting',
                                                               overridden=True))
            # Saving the inherited team again stops overriding it.
            apple_signing.save(DESCRIPTOR, project, {'apple.team': 'TEAM000001'})
            self.assertEqual(apple_signing.build_values(DESCRIPTOR, project)['origins']['team'], 'general')

    def test_the_general_setting_is_validated_and_can_be_cleared(self):
        for bad in (dict(team='short'), dict(style='11111111-1111-1111-1111-111111111111')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                apple_signing.save_general(**bad)
        self.assertEqual(apple_signing.save_general(team='TEAM000001'), {'apple.team': 'TEAM000001'})
        self.assertEqual(apple_signing.save_general(team=''), {})

    def test_the_settings_command_shows_and_sets_the_general_team(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from build_manager.cli import main
        registry = self.root / 'registry'

        def run(*argv):
            stream = StringIO()
            with redirect_stdout(stream):
                self.assertEqual(main(['--registry', str(registry), 'settings', 'apple', *argv]), 0)
            return json.loads(stream.getvalue().splitlines()[-1])
        self.assertEqual(run()['general'], dict(team='', style=''))
        shown = run('--team', 'TEAM000001', '--style', 'automatic')
        self.assertEqual(shown['general'], dict(team='TEAM000001', style='automatic'))
        self.assertEqual(apple_signing.general()['apple.team'], 'TEAM000001')
        self.assertEqual(run('--clear-team')['general']['team'], '')


class XcodeRefreshTests(unittest.TestCase):
    """What `refresh` asks xcodebuild, and what it tells the person when Xcode says no."""
    KEY = ['-authenticationKeyPath', '/keys/AuthKey.p8', '-authenticationKeyID', 'KEY', '-authenticationKeyIssuerID',
           'ISSUER']
    ONE, TWO = '00008110-000000000000001E', '00008120-000000000000002E'

    def run_refresh(self, answers, devices=(), key=True, **options):
        calls = []

        def xcodebuild(command, **_):
            calls.append(command)
            code, output = answers.pop(0)
            return mock.Mock(returncode=code, stdout=output, stderr='')
        with mock.patch.object(apple_signing.sys, 'platform', 'darwin'), \
                mock.patch.object(apple_signing, 'authentication_key', return_value=self.KEY if key else []), \
                mock.patch.object(apple_signing.subprocess, 'run', side_effect=xcodebuild):
            problem = apple_signing.refresh(APP, 'TEAM000001', devices=devices, **options)
        destinations = [command[command.index('-destination') + 1] for command in calls]
        keyed = ['-authenticationKeyPath' in command for command in calls]
        return problem, destinations, keyed

    def test_every_device_is_built_for_so_each_is_registered(self):
        problem, destinations, _ = self.run_refresh([(0, ''), (0, '')], [self.ONE, self.TWO])
        self.assertEqual((problem, destinations), ('', ['id=' + self.ONE, 'id=' + self.TWO]))

    def test_an_unreachable_device_falls_back_to_the_generic_destination_instead_of_a_false_success(self):
        unreachable = (70, 'xcodebuild: error: Unable to find a destination matching the provided destination')
        problem, destinations, _ = self.run_refresh([unreachable, (0, '')], [self.ONE])
        self.assertEqual((problem, destinations), ('', ['id=' + self.ONE, 'generic/platform=iOS']))
        # The generic build's own failure is reported, not hidden behind the skipped device.
        problem, destinations, _ = self.run_refresh([unreachable, (65, 'error: something else')], [self.ONE])
        self.assertEqual(destinations, ['id=' + self.ONE, 'generic/platform=iOS'])
        self.assertIn('could not refresh', problem)
        # One reachable device is enough: no generic build.
        problem, destinations, _ = self.run_refresh([unreachable, (0, '')], [self.ONE, self.TWO])
        self.assertEqual((problem, destinations), ('', ['id=' + self.ONE, 'id=' + self.TWO]))

    def test_a_refused_key_is_retried_with_the_xcode_account(self):
        refused = (65, 'error: Authentication failed: The request could not be completed (bearer token).')
        problem, destinations, keyed = self.run_refresh([refused, (0, '')], app_groups=['group.' + APP])
        self.assertEqual((problem, keyed), ('', [True, False]))
        self.assertEqual(destinations, ['generic/platform=iOS'] * 2)

    def test_a_refused_key_with_no_account_says_what_happened_and_never_that_the_key_is_revoked(self):
        refused = (65, 'error: Authentication failed: bearer token rejected')
        problem, _, keyed = self.run_refresh([refused, (65, 'error: No Accounts: Add a new account in Accounts')],
                                             app_groups=['group.' + APP])
        self.assertEqual(keyed, [True, False])
        self.assertIn('group.' + APP, problem)
        self.assertIn('does not mean the key is revoked', problem)
        self.assertIn('Xcode › Settings › Accounts', problem)
        self.assertNotIn('Add an App Store Connect API key', problem)

    def test_an_account_the_locked_mac_hides_is_not_called_signed_out(self):
        refused = (65, 'error: Authentication failed: bearer token rejected')
        hidden = (65, 'DVTDeveloperAccountManager: Failed to load credentials for ABC: Error '
                      'Domain=DVTSecErrorDomain Code=-25308 "User interaction is not allowed."\n'
                      'error: No Accounts: Add a new account in Accounts settings.')
        for results, key in (([refused, hidden], True), ([hidden], False)):
            problem, _, _ = self.run_refresh(results, key=key)
            self.assertIn('Unlock the Mac', problem)
            self.assertNotIn('no Apple ID', problem)

    def test_no_account_and_no_key_asks_for_either(self):
        problem, _, keyed = self.run_refresh([(65, 'error: No Accounts')], key=False)
        self.assertEqual(keyed, [False])
        self.assertIn('Add an App Store Connect API key', problem)

    def test_the_refresh_reason_comes_before_the_profile_gaps(self):
        declared = apple_signing.spec(TARGETS)
        values = {'apple.team': 'TEAM000001', 'apple.profile': 'automatic'}
        bare = dict(APP_CLOUD, udids=[])
        apple_signing._refreshed.clear()
        with mock.patch.object(apple_signing, 'installed_profiles', return_value=[bare]), \
                mock.patch.object(apple_signing, 'refresh', return_value='Xcode refused the key.'):
            resolved = apple_signing._refreshed_resolution(declared, values, apple_signing.resolve(declared, values),
                                                           [])
        self.assertEqual(resolved['problems'][0], 'Xcode refused the key.')
        self.assertIn(GROUP, ' '.join(resolved['problems'][1:]))


if __name__ == '__main__':
    unittest.main()
