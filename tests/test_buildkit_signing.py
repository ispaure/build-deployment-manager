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
        self.calls, self.signed = [], {}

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
            return subprocess.CompletedProcess(argv, 0, b'', b'')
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
        rights = self.tools.signed['Game.app']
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


if __name__ == '__main__':
    unittest.main()
