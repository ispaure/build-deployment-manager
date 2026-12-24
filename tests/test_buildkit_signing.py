"""buildkit.signing: xcodebuild arguments, export options, re-signing, verification, identities.

security and codesign are faked: profiles are plain plists on disk, identities a fixed listing,
and signing records the entitlements each bundle was signed with.
"""
import datetime
import hashlib
from pathlib import Path
import plistlib
import subprocess
from tempfile import TemporaryDirectory
import unittest

from build_manager.buildkit import signing

TEAM, APP = 'TEAM000001', 'io.example.game'
WIDGET, GROUP = APP + '.widget', 'group.' + APP
CERT, OTHER_CERT = b'development-certificate', b'distribution-certificate'
SHA1 = hashlib.sha1(CERT).hexdigest().upper()
DIST_SHA1 = hashlib.sha1(OTHER_CERT).hexdigest().upper()
FUTURE = datetime.datetime(2099, 1, 1)
SETTINGS = {
    'apple.team': TEAM, 'apple.bundle_id': APP, 'apple.profile': 'AAAA-APP', 'apple.icloud_container': '',
    'apple.entitlements': ['com.apple.developer.kernel.increased-memory-limit'], 'apple.app_groups': [GROUP],
    'apple.keychain_groups': [], 'apple.problems': [],
    'apple.targets': [dict(name='widget', bundle_id=WIDGET, platform='ios', profile='AAAA-WIDGET', icloud_container='',
                           entitlements=[], app_groups=[GROUP], keychain_groups=[], problems=[])],
    'apple.distribution': {APP: 'BBBB-APP', WIDGET: 'BBBB-WIDGET'},
    'apple.xcodebuild_authentication': ['-authenticationKeyPath', '/keys/AuthKey.p8', '-authenticationKeyID', 'K',
                                        '-authenticationKeyIssuerID', 'I'],
}


def profile(uuid, bundle, *, development=True, groups=(GROUP,), flags=(), team=TEAM):
    entitlements = {'application-identifier': f'{team}.{bundle}', 'keychain-access-groups': [f'{team}.*'],
                    signing.APP_GROUPS: list(groups), 'get-task-allow': development, **{flag: True for flag in flags}}
    if not development:
        entitlements['beta-reports-active'] = True
    return dict(UUID=uuid, TeamIdentifier=[team], ApplicationIdentifierPrefix=[team], Entitlements=entitlements,
                ExpirationDate=FUTURE, ProvisionedDevices=['00008130-001C30122612001C'] if development else [],
                DeveloperCertificates=[CERT if development else OTHER_CERT])


def key(path):
    """A bundle's path from its app down, the same in every temporary copy."""
    parts = Path(path).parts
    return '/'.join(parts[max(i for i, part in enumerate(parts) if part.endswith('.app') and 'signed' not in part):])


class FakeTools:
    def __init__(self):
        self.calls, self.signed, self.sha1 = [], {}, {}

    def __call__(self, argv, **options):
        self.calls.append(argv)
        tool = Path(argv[0]).name
        if tool == 'security' and argv[1] == 'cms':
            return subprocess.CompletedProcess(argv, 0, Path(argv[-1]).read_bytes(), b'')
        if tool == 'security':
            listing = (f'  1) {SHA1} "Apple Development: Dev (ABCDE12345)"\n'
                       f'  2) {DIST_SHA1} "Apple Distribution: Example (TEAM000001)"\n     2 valid identities found\n')
            return subprocess.CompletedProcess(argv, 0, listing, '')
        if tool == 'codesign' and '--force' in argv:
            target = argv[-1]
            entitled = argv[argv.index('--entitlements') + 1] if '--entitlements' in argv else None
            self.signed[key(target)] = plistlib.loads(Path(entitled).read_bytes()) if entitled else {}
            info = Path(target) / 'Info.plist'
            self.sha1[key(target)] = (argv[argv.index('--sign') + 1],
                                      plistlib.loads(info.read_bytes())['CFBundleIdentifier'] if info.is_file()
                                      else Path(target).stem)
            return subprocess.CompletedProcess(argv, 0, b'', b'')
        if tool == 'codesign' and argv[1] in ('-dvvv', '-d') and argv[2:3] != ['--entitlements']:
            sha1, identifier = self.sha1[key(argv[-1])]
            if argv[1] == '-d':
                return subprocess.CompletedProcess(argv, 0, f'designated => identifier "{identifier}" and anchor apple '
                                                   f'generic and certificate leaf[subject.OU] = {TEAM}', '')
            return subprocess.CompletedProcess(argv, 0, '', f'Identifier={identifier}\nTeamIdentifier={TEAM}\n'
                                               f'CDHash=hash-{Path(argv[-1]).name}\n')
        if tool == 'codesign' and any(part.startswith('-R=') for part in argv):
            sha1, identifier = self.sha1[key(argv[-1])]
            wanted = next(part for part in argv if part.startswith('-R='))
            ok = f'identifier "{identifier}"' in wanted and ('H"' not in wanted or f'H"{sha1}"' in wanted)
            return subprocess.CompletedProcess(argv, 0 if ok else 3, b'', b'')
        if tool == 'codesign' and '-d' in argv:
            return subprocess.CompletedProcess(argv, 0, b'Executable=x\n' + plistlib.dumps(self.signed.get(key(argv[-1]), {})),
                                               b'')
        return subprocess.CompletedProcess(argv, 0, b'', b'')


class SigningTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.home = self.root / 'home'
        profiles = self.home / signing.PROFILE_DIRECTORIES[0]
        profiles.mkdir(parents=True)
        self.profiles = {
            'AAAA-APP': profile('AAAA-APP', APP, flags=['com.apple.developer.kernel.increased-memory-limit']),
            'AAAA-WIDGET': profile('AAAA-WIDGET', WIDGET),
            'BBBB-APP': profile('BBBB-APP', APP, development=False,
                                flags=['com.apple.developer.kernel.increased-memory-limit']),
            'BBBB-WIDGET': profile('BBBB-WIDGET', WIDGET, development=False),
        }
        for uuid, data in self.profiles.items():
            (profiles / f'{uuid}.mobileprovision').write_bytes(plistlib.dumps(data))
        self.app = self.root / 'Game.app'
        for bundle, identifier in ((self.app, APP), (self.app / 'PlugIns/Widget.appex', WIDGET)):
            (bundle / 'Frameworks/Lib.framework').mkdir(parents=True)
            (bundle / 'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier=identifier)))
        self.tools = FakeTools()
        self.values = signing.values(SETTINGS)

    def test_values_come_from_settings_or_a_bridge_request(self):
        bridge = {key[len('apple.'):]: value for key, value in SETTINGS.items()}
        self.assertEqual(signing.values(bridge), self.values)
        self.assertEqual([row['bundle_id'] for row in signing.bundles(self.values)], [APP, WIDGET])

    def test_xcodebuild_arguments_for_development_and_distribution(self):
        development = signing.xcodebuild_arguments(self.values)
        for argument in ('-allowProvisioningUpdates', '-allowProvisioningDeviceRegistration', '/keys/AuthKey.p8',
                         'CODE_SIGN_STYLE=Automatic', 'DEVELOPMENT_TEAM=' + TEAM, 'BUILD_MANAGER_BUNDLE_ID=' + APP,
                         'BUILD_MANAGER_BUNDLE_ID_WIDGET=' + WIDGET):
            self.assertIn(argument, development)
        self.assertFalse(any(argument.startswith('PRODUCT_BUNDLE_IDENTIFIER') for argument in development))
        distribution = signing.xcodebuild_arguments(self.values, distribution=True)
        for argument in ('CODE_SIGN_STYLE=Manual', 'CODE_SIGN_IDENTITY=Apple Distribution',
                         'BUILD_MANAGER_PROFILE=BBBB-APP', 'BUILD_MANAGER_PROFILE_WIDGET=BBBB-WIDGET'):
            self.assertIn(argument, distribution)
        self.assertNotIn('-allowProvisioningUpdates', distribution)
        with self.assertRaisesRegex(signing.SigningError, WIDGET):
            signing.xcodebuild_arguments(dict(self.values, distribution={APP: 'BBBB-APP'}), distribution=True)
        with self.assertRaisesRegex(signing.SigningError, 'not ready'):
            signing.xcodebuild_arguments(dict(self.values, problems=['Enter the team.']))

    def test_export_options_name_each_profile_or_let_xcode_choose(self):
        manual = signing.export_options(self.values)
        self.assertEqual((manual['signingStyle'], manual['teamID'], manual['provisioningProfiles']),
                         ('manual', TEAM, {APP: 'BBBB-APP', WIDGET: 'BBBB-WIDGET'}))
        self.assertEqual(signing.export_options(self.values, automatic=True)['signingStyle'], 'automatic')

    def test_resign_signs_inside_out_with_each_bundles_profile(self):
        output = self.root / 'signed/Game.app'
        result = signing.resign(self.app, output, self.values, home=self.home, run=self.tools,
                                devices=['00008130-001C30122612001C'])
        order = [Path(argv[-1]).name for argv in self.tools.calls if Path(argv[0]).name == 'codesign' and '--force' in argv]
        self.assertEqual(order, ['Lib.framework', 'Widget.appex', 'Lib.framework', 'Game.app'])
        self.assertEqual([row['profile'] for row in result['bundles']], ['AAAA-WIDGET', 'AAAA-APP'])
        app_rights = self.tools.signed['Game.app']
        self.assertEqual(app_rights['application-identifier'], f'{TEAM}.{APP}')
        self.assertEqual(app_rights[signing.APP_GROUPS], [GROUP])
        self.assertEqual(app_rights['keychain-access-groups'], [f'{TEAM}.{APP}'])
        self.assertTrue(app_rights['com.apple.developer.kernel.increased-memory-limit'])
        self.assertTrue(app_rights['get-task-allow'])
        self.assertEqual(plistlib.loads((output / 'PlugIns/Widget.appex/embedded.mobileprovision').read_bytes())['UUID'],
                         'AAAA-WIDGET')

    def test_resign_for_distribution_uses_app_store_profiles(self):
        result = signing.resign(self.app, self.root / 'Game-store.app', self.values, distribution=True, home=self.home,
                                run=self.tools)
        self.assertEqual(result['identity'], 'Apple Distribution: Example (TEAM000001)')
        rights = self.tools.signed['Game-store.app']  # an .app output is signed where it is written
        self.assertEqual((rights['get-task-allow'], rights['beta-reports-active']), (False, True))

    def test_resign_refuses_what_the_profiles_or_declaration_do_not_cover(self):
        (self.app / 'PlugIns/Share.appex').mkdir()
        (self.app / 'PlugIns/Share.appex/Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier=APP + '.share')))
        with self.assertRaisesRegex(signing.SigningError, 'apple_signing.targets'):
            signing.resign(self.app, self.root / 'x.app', self.values, home=self.home, run=self.tools)
        (self.app / 'PlugIns/Share.appex/Info.plist').unlink()
        (self.app / 'PlugIns/Share.appex').rmdir()
        bare = profile('AAAA-WIDGET', WIDGET, groups=())
        (self.home / signing.PROFILE_DIRECTORIES[0] / 'AAAA-WIDGET.mobileprovision').write_bytes(plistlib.dumps(bare))
        with self.assertRaisesRegex(signing.SigningError, 'App Groups ' + GROUP):
            signing.resign(self.app, self.root / 'x.app', self.values, home=self.home, run=self.tools)
        (self.home / signing.PROFILE_DIRECTORIES[0] / 'AAAA-WIDGET.mobileprovision').write_bytes(
            plistlib.dumps(self.profiles['AAAA-WIDGET']))
        with self.assertRaisesRegex(signing.SigningError, 'does not cover 00008160'):
            signing.resign(self.app, self.root / 'x.app', self.values, home=self.home,
                           run=self.tools, devices=['00008160-001E79182260000A'])
        with self.assertRaisesRegex(signing.SigningError, 'app-store profile, not development'):
            signing.resign(self.app, self.root / 'x.app', dict(self.values, profile='BBBB-APP'),
                           home=self.home, run=self.tools)

    def test_verify_checks_every_bundle(self):
        output = self.root / 'signed/Game.app'
        signing.resign(self.app, output, self.values, home=self.home, run=self.tools)
        good = signing.verify(output, self.values, run=self.tools, devices=['00008130-001C30122612001C'])
        self.assertEqual(good['problems'], [])
        self.assertEqual([row['bundle_id'] for row in good['bundles']], [APP, WIDGET])
        bad = signing.verify(output, dict(self.values, team='OTHERTEAM1'), distribution=True, run=self.tools,
                             devices=['00008160-001E79182260000A'])
        text = ' '.join(bad['problems'])
        self.assertIn('not app-store', text)
        self.assertIn('not OTHERTEAM1', text)
        self.tools.signed = {key: {k: v for k, v in value.items() if k != signing.APP_GROUPS}
                             for key, value in self.tools.signed.items()}
        self.assertIn('lacks ' + GROUP, ' '.join(signing.verify(output, self.values, run=self.tools)['problems']))

    def test_identity_follows_the_profile_or_needs_one_candidate(self):
        self.assertEqual(signing.identity(self.profiles['AAAA-APP'], run=self.tools)[0], SHA1)
        self.assertEqual(signing.identity(purpose='distribution', run=self.tools)[0], DIST_SHA1)
        with self.assertRaisesRegex(signing.SigningError, 'No Developer ID Application'):
            signing.identity(purpose='developer-id', run=self.tools)
        stranger = dict(self.profiles['AAAA-APP'], DeveloperCertificates=[b'elsewhere'])
        with self.assertRaisesRegex(signing.SigningError, 'keychain'):
            signing.identity(stranger, run=self.tools)




from contextlib import contextmanager  # noqa: E402
import shutil  # noqa: E402

REAL_COPYTREE = shutil.copytree


@contextmanager
def mock_clone():
    """Record clones; make them with a plain copy so the test needs no APFS volume."""
    from unittest import mock
    made = []
    copy = REAL_COPYTREE

    def fake(source, target):
        made.append((Path(source), Path(target)))
        copy(source, target, symlinks=True)
        return 'clone'
    with mock.patch.object(signing, 'clone', side_effect=fake):
        yield made


class CopyTests(unittest.TestCase):
    """Large bundles: signing in place, reading in place, and clones instead of copies."""

    def setUp(self):
        SigningTests.setUp(self)  # clone() is the only copy signing makes; mock_clone records each one

    def test_an_app_is_signed_and_verified_where_it_is(self):
        with mock_clone() as clones:
            result = signing.resign(self.app, None, self.values, home=self.home, run=self.tools)
            self.assertEqual(result['output'], str(self.app))
            self.assertEqual(clones, [])
            self.assertTrue((self.app / 'embedded.mobileprovision').is_file())
            self.assertEqual(signing.verify(self.app, self.values, run=self.tools)['problems'], [])
            self.assertEqual(clones, [])
        self.assertEqual([path.name for path in self.root.iterdir() if path.name.startswith('.build-manager')], [])

    def test_an_app_output_starts_as_a_clone_and_archives_pack_from_one(self):
        with mock_clone() as clones:
            signing.resign(self.app, self.root / 'out/Game.app', self.values, home=self.home, run=self.tools)
            self.assertEqual(clones, [(self.app, self.root / 'out/Game.app')])
            self.assertFalse((self.app / 'embedded.mobileprovision').exists())
            signing.resign(self.app, self.root / 'out/Game.ipa', self.values, home=self.home, run=self.tools)
            self.assertEqual(len(clones), 3)  # the working copy, then the Payload folder
        self.assertEqual(sorted(path.name for path in (self.root / 'out').iterdir()), ['Game.app'])  # no scratch left
        self.assertEqual(self.tools.calls[-1][-1], str(self.root / 'out/Game.ipa'))
        with self.assertRaisesRegex(signing.SigningError, 'in place'):
            signing.resign(self.root / 'Game.zip', None, self.values, home=self.home, run=self.tools)

    def test_clone_falls_back_to_a_copy(self):
        target = self.root / 'copy/Game.app'
        self.assertIn(signing.clone(self.app, target), ('clone', 'copy'))
        self.assertTrue((target / 'PlugIns/Widget.appex/Info.plist').is_file())


class ByHandTests(unittest.TestCase):
    """Outside a Manager run, the helper reads the Manager's own settings."""

    def test_values_come_from_the_registered_checkout_or_the_general_team(self):
        from types import SimpleNamespace
        from unittest import mock
        from build_manager import apple_signing
        with TemporaryDirectory() as folder:
            root = Path(folder) / 'game'
            (root / 'tools').mkdir(parents=True)
            registry = SimpleNamespace(read=lambda: dict(projects={'k': dict(name='Game', root=str(root))}),
                                       path=Path(folder) / 'projects/index.json')
            built = dict(team=TEAM, bundle_id=APP, profile='AAAA-APP', problems=[],
                         xcodebuild_authentication=['-authenticationKeyPath', '/keys/K.p8'])
            with mock.patch('build_manager.registry.Registry', return_value=registry), \
                    mock.patch('build_manager.registry.read_project_descriptor', return_value=({}, 'digest')), \
                    mock.patch.object(apple_signing, 'build_values', return_value=built) as build, \
                    mock.patch.object(apple_signing, 'general', return_value={'apple.team': 'GENERAL001'}), \
                    mock.patch.object(apple_signing, 'authentication_key', return_value=['-authenticationKeyPath', 'g']):
                found = signing.values(environment={}, directory=root / 'tools')
                self.assertEqual((found['team'], found['bundle_id'], found['source']), (TEAM, APP, 'project Game'))
                self.assertEqual(build.call_args.kwargs, dict(refresh=False))
                elsewhere = signing.values(environment={}, directory=Path(folder))
                self.assertEqual((elsewhere['team'], elsewhere['authentication'], elsewhere['source']),
                                 ('GENERAL001', ['-authenticationKeyPath', 'g'], 'Manager general setting'))
                self.assertEqual(signing.values(environment={signing.SETTINGS: '{}'})['team'], '')


class RequirementTests(unittest.TestCase):
    def setUp(self):
        SigningTests.setUp(self)

    def test_verify_checks_each_bundles_requirement_and_reports_its_cdhash(self):
        output = self.root / 'signed/Game.app'
        signing.resign(self.app, output, self.values, home=self.home, run=self.tools)
        report = signing.verify(output, self.values, requirement=True, certificate=SHA1,
                                cdhashes={'Game.app': 'hash-Game.app'}, run=self.tools)
        self.assertEqual(report['problems'], [])
        self.assertEqual([row['path'] for row in report['code']],
                         ['Game.app/Frameworks/Lib.framework', 'Game.app/PlugIns/Widget.appex/Frameworks/Lib.framework',
                          'Game.app', 'Game.app/PlugIns/Widget.appex'])
        self.assertEqual(report['code'][2]['identifier'], APP)
        pinned = signing.verify(output, self.values, certificate=DIST_SHA1, cdhashes={WIDGET: 'other'}, run=self.tools)
        text = ' '.join(pinned['problems'])
        self.assertIn('does not satisfy', text)
        self.assertIn('not the recorded other', text)
        self.assertNotIn('code', signing.verify(output, self.values, run=self.tools))


class TvSigningTests(unittest.TestCase):
    """A tvOS app sharing the iOS app's bundle ID signs with its own tvOS profiles."""

    def setUp(self):
        SigningTests.setUp(self)
        settings = dict(SETTINGS, **{'apple.targets': [*SETTINGS['apple.targets'],
            dict(name='tv', bundle_id=APP, platform='tvos', profile='CCCC-TV', distribution_profile='DDDD-TV',
                 icloud_container='', entitlements=[], app_groups=[], keychain_groups=[], problems=[])]})
        self.values = signing.values(settings)
        folder = self.home / signing.PROFILE_DIRECTORIES[0]
        for uuid, development in (('CCCC-TV', True), ('DDDD-TV', False)):
            (folder / f'{uuid}.mobileprovision').write_bytes(plistlib.dumps(
                dict(profile(uuid, APP, development=development, groups=()), Platform=['tvOS'])))
        self.tv = self.root / 'TV/Game.app'
        (self.tv / 'Frameworks/Lib.framework').mkdir(parents=True)
        (self.tv / 'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier=APP,
                                                                 CFBundleSupportedPlatforms=['AppleTVOS'])))

    def test_tvos_arguments_and_export_use_the_tvos_bundles(self):
        development = signing.xcodebuild_arguments(self.values, platform='tvos')
        self.assertIn('BUILD_MANAGER_BUNDLE_ID=' + APP, development)
        self.assertIn('BUILD_MANAGER_BUNDLE_ID_TV=' + APP, development)
        self.assertNotIn('BUILD_MANAGER_BUNDLE_ID_WIDGET=' + WIDGET, development)
        distribution = signing.xcodebuild_arguments(self.values, platform='tvos', distribution=True)
        self.assertIn('BUILD_MANAGER_PROFILE=DDDD-TV', distribution)
        self.assertEqual(signing.export_options(self.values, platform='tvos')['provisioningProfiles'], {APP: 'DDDD-TV'})
        self.assertEqual(signing.export_options(self.values)['provisioningProfiles'],
                         {APP: 'BBBB-APP', WIDGET: 'BBBB-WIDGET'})
        with self.assertRaisesRegex(signing.SigningError, 'Developer ID'):
            signing.bundles(self.values, 'macos')

    def test_a_tvos_app_is_resigned_and_verified_with_its_tvos_profile(self):
        output = self.root / 'signed-tv/Game.app'
        result = signing.resign(self.tv, output, self.values, home=self.home, run=self.tools)
        self.assertEqual([row['profile'] for row in result['bundles']], ['CCCC-TV'])
        report = signing.verify(output, self.values, run=self.tools)
        self.assertEqual(report['problems'], [])
        self.assertEqual(signing.resign(self.tv, self.root / 'store-tv/Game.app', self.values, distribution=True,
                                        home=self.home, run=self.tools)['bundles'][0]['profile'], 'DDDD-TV')


if __name__ == '__main__':
    unittest.main()
