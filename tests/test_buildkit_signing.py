"""buildkit.signing: xcodebuild arguments, export options, re-signing, verification, identities.

security and codesign are faked: profiles are plain plists on disk, identities a fixed listing,
and signing records the entitlements each bundle was signed with.
"""
import datetime
import hashlib
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
import zipfile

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
            if argv[1] == '-d':  # codesign's default requirement names the leaf's CN, not the team
                name = 'Apple Development: Dev (ABCDE12345)' if sha1 == SHA1 else 'Apple Distribution: Example (TEAM000001)'
                return subprocess.CompletedProcess(argv, 0, f'designated => identifier "{identifier}" and anchor apple '
                                                   f'generic and certificate leaf[subject.CN] = "{name}" and '
                                                   'certificate 1[field.1.2.840.113635.100.6.2.1] /* exists */', '')
            return subprocess.CompletedProcess(argv, 0, '', f'Identifier={identifier}\nTeamIdentifier={TEAM}\n'
                                               f'CDHash=hash-{Path(argv[-1]).name}\n')
        if tool == 'codesign' and any(part.startswith('-R=') for part in argv):
            sha1, identifier = self.sha1[key(argv[-1])]
            wanted = next(part for part in argv if part.startswith('-R='))
            named = re.findall(r'H"([0-9A-F]+)"', wanted)
            ok = (('identifier "' not in wanted or f'identifier "{identifier}"' in wanted)
                  and (not named or sha1 in named) and (f'subject.OU] = "{TEAM}"' in wanted or 'subject.OU' not in wanted))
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
        self.assertNotIn('keychain-access-groups', app_rights)  # undeclared, though the wildcard grants it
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

    def test_verify_fails_an_embedded_store_profile_that_lacks_a_declared_capability(self):
        output = self.root / 'Game-store.app'
        signing.resign(self.app, output, self.values, distribution=True, home=self.home, run=self.tools)
        self.assertEqual(signing.verify(output, self.values, distribution=True, run=self.tools)['problems'], [])
        bare = profile('BBBB-WIDGET', WIDGET, development=False, groups=())
        (output / 'PlugIns/Widget.appex/embedded.mobileprovision').write_bytes(plistlib.dumps(bare))
        self.assertIn(f'{WIDGET}: The embedded profile lacks {GROUP}.',
                      signing.verify(output, self.values, distribution=True, run=self.tools)['problems'])

    def test_an_automatic_build_may_embed_a_profile_xcode_made_mid_build(self):
        signing.resign(self.app, None, self.values, home=self.home, run=self.tools)
        # Xcode refreshed the app's development profile during the build: a new UUID, same grants.
        fresh = profile('CCCC-APP', APP, flags=['com.apple.developer.kernel.increased-memory-limit'])
        (self.app / 'embedded.mobileprovision').write_bytes(plistlib.dumps(fresh))
        strict = signing.verify(self.app, self.values, run=self.tools)
        self.assertIn(f"{APP}: It embeds profile CCCC-APP, not the Manager's AAAA-APP.", strict['problems'])
        report = signing.verify(self.app, self.values, automatic=True, run=self.tools)
        self.assertEqual(report['problems'], [])
        app_row = report['bundles'][0]
        self.assertEqual((app_row['profile'], app_row['resolved'], app_row['profile_changed']),
                         ('CCCC-APP', 'AAAA-APP', True))
        self.assertFalse(report['bundles'][1]['profile_changed'])
        # Every other check still applies to the profile Xcode chose.
        for bad, problem in ((profile('CCCC-APP', APP), 'The embedded profile lacks'),
                             (profile('CCCC-APP', APP, team='TEAM000002',
                                      flags=['com.apple.developer.kernel.increased-memory-limit']), 'not TEAM000001'),
                             (dict(fresh, ProvisionedDevices=[]), 'does not cover'),
                             (dict(fresh, ExpirationDate=datetime.datetime(2000, 1, 1)), 'expired'),
                             (dict(fresh, DeveloperCertificates=[OTHER_CERT]), 'certificate')):
            with self.subTest(problem=problem):
                (self.app / 'embedded.mobileprovision').write_bytes(plistlib.dumps(bad))
                found = signing.verify(self.app, self.values, automatic=True, devices=['00008130-001C30122612001C'],
                                       run=self.tools)
                self.assertTrue(any(problem in line for line in found['problems']), found['problems'])

    def test_an_xcode_managed_development_profile_xcode_regenerated_passes_without_the_flag(self):
        signing.resign(self.app, None, self.values, home=self.home, run=self.tools)
        fresh = dict(profile('CCCC-APP', APP, flags=['com.apple.developer.kernel.increased-memory-limit']),
                     IsXcodeManaged=True)
        (self.app / 'embedded.mobileprovision').write_bytes(plistlib.dumps(fresh))
        report = signing.verify(self.app, self.values, run=self.tools)
        self.assertEqual(report['problems'], [])
        self.assertTrue(report['bundles'][0]['profile_changed'])
        manual = dict(fresh, IsXcodeManaged=False)
        (self.app / 'embedded.mobileprovision').write_bytes(plistlib.dumps(manual))
        self.assertIn(f"{APP}: It embeds profile CCCC-APP, not the Manager's AAAA-APP.",
                      signing.verify(self.app, self.values, run=self.tools)['problems'])

    def test_profile_gaps_cover_keychain_groups_only_when_declared(self):
        row = dict(entitlements=[], app_groups=[], icloud_container='', keychain_groups=[])
        self.assertEqual(signing.profile_gaps({}, row, TEAM), [])
        row['keychain_groups'] = ['shared']
        self.assertEqual(signing.profile_gaps({signing.KEYCHAIN_GROUPS: [f'{TEAM}.{APP}']}, row, TEAM),
                         [f'{TEAM}.shared'])
        self.assertEqual(signing.profile_gaps({signing.KEYCHAIN_GROUPS: [f'{TEAM}.*']}, row, TEAM), [])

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

    @unittest.skipUnless(Path(signing.ZIP).is_file(), 'needs macOS zip')
    def test_an_ipa_starts_with_the_app_info_plist_and_keeps_links(self):
        app = self.root / 'work/Game.app'
        (app / 'Frameworks/A.framework').mkdir(parents=True)
        for name in ('Game', '_CodeSignature/CodeResources', 'Frameworks/A.framework/A'):
            (app / name).parent.mkdir(parents=True, exist_ok=True)
            (app / name).write_bytes(name.encode())
        (app / 'Info.plist').write_bytes(b'plist')
        (app / 'Frameworks/A.framework/Current').symlink_to('A')
        output = self.root / 'out/Game.ipa'
        with mock.patch.object(signing, 'clone', side_effect=lambda source, target: shutil.copytree(
                source, target, symlinks=True)):
            signing.write(app, output)
        with zipfile.ZipFile(output) as archive:
            names = archive.namelist()
            link = archive.getinfo('Payload/Game.app/Frameworks/A.framework/Current')
        self.assertEqual(names[0], 'Payload/Game.app/Info.plist')
        self.assertEqual(names.count('Payload/Game.app/Info.plist'), 1)
        self.assertTrue(stat.S_ISLNK(link.external_attr >> 16))
        self.assertFalse([name for name in names if '__MACOSX' in name or '/._' in name])
        self.assertEqual(sorted(path.name for path in output.parent.iterdir()), ['Game.ipa'])

    def test_an_app_output_starts_as_a_clone_and_archives_pack_from_one(self):
        with mock_clone() as clones:
            signing.resign(self.app, self.root / 'out/Game.app', self.values, home=self.home, run=self.tools)
            self.assertEqual(clones, [(self.app, self.root / 'out/Game.app')])
            self.assertFalse((self.app / 'embedded.mobileprovision').exists())
            signing.resign(self.app, self.root / 'out/Game.ipa', self.values, home=self.home, run=self.tools)
            self.assertEqual(len(clones), 3)  # the working copy, then the Payload folder
        self.assertEqual(sorted(path.name for path in (self.root / 'out').iterdir()), ['Game.app'])  # no scratch left
        first, rest = self.tools.calls[-2:]
        self.assertEqual((first[:5], first[5:]), ([signing.ZIP, '-q', '-X', '-y', str(self.root / 'out/Game.ipa')],
                                                  ['Payload/Game.app/Info.plist']))
        self.assertEqual(rest[-3:], ['-r', str(self.root / 'out/Game.ipa'), 'Payload'])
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



class NolfGapTests(unittest.TestCase):
    """What a re-signing project checks around resign: its own output, the profile, the keychain."""

    def setUp(self):
        SigningTests.setUp(self)

    def test_resigns_output_passes_its_own_requirement_check(self):
        output = self.root / 'signed/Game.app'
        result = signing.resign(self.app, output, self.values, home=self.home, run=self.tools)
        self.assertEqual((result['identity_sha1'], result['bundles'][-1]['identity_sha1']), (SHA1, SHA1))
        report = signing.verify(output, self.values, requirement=True, certificate=result['identity_sha1'],
                                run=self.tools)
        self.assertEqual(report['problems'], [])
        self.assertIn('subject.CN', report['code'][-2]['designated'])  # reported as codesign wrote it

    def test_verify_checks_the_managers_profile_and_the_profiles_certificate(self):
        output = self.root / 'signed/Game.app'
        signing.resign(self.app, output, self.values, home=self.home, run=self.tools)
        other = dict(self.values, profile='CCCC-OTHER')
        self.assertIn(f'{APP}: It embeds profile AAAA-APP, not the Manager\'s CCCC-OTHER.',
                      signing.verify(output, other, run=self.tools)['problems'])
        self.tools.sha1['Game.app'] = (DIST_SHA1, APP)  # signed with a certificate the profile does not name
        self.assertIn(f'{APP}: It is not signed with a certificate its embedded profile names.',
                      signing.verify(output, self.values, run=self.tools)['problems'])

    def test_profiles_are_checked_before_there_is_a_package(self):
        device, absent = '00008130-001C30122612001C', '00008140-000000000000001E'
        report = signing.check_profiles(self.values, devices=[device], home=self.home, run=self.tools)
        self.assertEqual(report['problems'], [])
        self.assertEqual([(row['bundle_id'], row['profile'], row['covered'], row['identity_sha1'])
                          for row in report['bundles']],
                         [(APP, 'AAAA-APP', [device], SHA1), (WIDGET, 'AAAA-WIDGET', [device], SHA1)])
        missing = signing.check_profiles(self.values, devices=[absent], home=self.home, run=self.tools)
        self.assertIn(f'{APP}: It does not cover {absent}.', missing['problems'])
        store = signing.check_profiles(self.values, distribution=True, home=self.home, run=self.tools)
        self.assertEqual([row['profile'] for row in store['bundles']], ['BBBB-APP', 'BBBB-WIDGET'])
        self.assertEqual(store['problems'], [])
        unresolved = signing.check_profiles(dict(self.values, profile=''), home=self.home, run=self.tools)
        self.assertIn(f'{APP}: No development profile is resolved.', unresolved['problems'])
        self.assertFalse(unresolved['bundles'][0]['installed'])
        self.assertTrue(report['bundles'][0]['installed'])
        lacking = signing.check_profiles(dict(self.values, app_groups=['group.io.example.other']), home=self.home,
                                         run=self.tools)
        self.assertIn(f'{APP}: It lacks group.io.example.other.', lacking['problems'])

    def test_declared_keychain_groups_are_written(self):
        values = dict(self.values, keychain_groups=['shared'])
        signing.resign(self.app, self.root / 'signed/Game.app', values, home=self.home, run=self.tools)
        self.assertEqual(self.tools.signed['Game.app']['keychain-access-groups'], [f'{TEAM}.{APP}', f'{TEAM}.shared'])


class IsolatedLoadingTests(unittest.TestCase):
    """The bootstrap loads the helpers in ``python -I``, importing only the standard library."""

    def test_the_bootstrap_loads_signing_in_an_isolated_interpreter(self):
        import json
        import sys
        manager = Path(signing.__file__).resolve().parents[3]
        guide = (manager / 'docs/development/project-integration.md').read_text()
        bootstrap = re.search(r"```python\n(\"\"\"Find the Manager's build helpers.*?)```", guide, re.S).group(1)
        probe = bootstrap + """
import json
before = set(sys.modules)
buildkit = load()
from build_manager.buildkit import signing
loaded = sorted(name for name in set(sys.modules) - before
                if name.split('.')[0] not in sys.stdlib_module_names and not name.startswith('_'))
print(json.dumps(dict(loaded=loaded, values=sorted(signing.values({'apple.team': 'TEAM000001'})))))
"""
        with TemporaryDirectory() as folder:
            script = Path(folder) / 'manager_helpers.py'
            script.write_text(probe)
            result = subprocess.run([sys.executable, '-I', str(script)], capture_output=True, text=True, check=False,
                                    env={'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()),
                                         'BUILD_MANAGER_HOME': str(manager)})
        self.assertEqual(result.returncode, 0, result.stderr)
        found = json.loads(result.stdout)
        self.assertEqual(found['loaded'], ['build_manager', 'build_manager.buildkit', 'build_manager.buildkit.signing'])
        self.assertIn('team', found['values'])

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
