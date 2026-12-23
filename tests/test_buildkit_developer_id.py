# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""buildkit.signing: designated requirements and CDHashes, Developer ID signing and notarization.

codesign, security, spctl, stapler, notarytool and ditto are faked: a signature is a record of
the identity, identifier, runtime flag and timestamp each path was signed with.
"""
import hashlib
import json
from pathlib import Path
import plistlib
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest

from build_manager.buildkit import signing

TEAM, APP = 'TEAM000001', 'io.example.game'
DEV_ID = hashlib.sha1(b'developer-id').hexdigest().upper()
DEVELOPMENT = hashlib.sha1(b'development').hexdigest().upper()
NAMES = {DEV_ID: f'Developer ID Application: Example ({TEAM})', DEVELOPMENT: f'Apple Development: Dev ({TEAM})'}
KEY = ['-authenticationKeyPath', '/keys/AuthKey_K.p8', '-authenticationKeyID', 'K', '-authenticationKeyIssuerID', 'I']
MACHO = b'\xcf\xfa\xed\xfe' + b'\0' * 12


def relative(path):
    parts = Path(path).parts
    return '/'.join(parts[max(i for i, part in enumerate(parts) if part.endswith('.app')):])


class FakeTools:
    def __init__(self, identities=(DEV_ID, DEVELOPMENT), notary='Accepted', gatekeeper=True, stapled=True):
        self.calls, self.signatures = [], {}
        self.identities, self.notary, self.gatekeeper, self.stapled = identities, notary, gatekeeper, stapled

    def done(self, argv, code=0, out='', err=''):
        return subprocess.CompletedProcess(argv, code, out, err)

    def __call__(self, argv, **options):
        self.calls.append(argv)
        tool = Path(argv[0]).name
        if tool == 'security':
            return self.done(argv, out=''.join(f'  {n}) {sha1} "{NAMES[sha1]}"\n'
                                               for n, sha1 in enumerate(self.identities, 1)))
        if tool == 'codesign':
            return self.codesign(argv)
        if tool == 'spctl':
            return self.done(argv, 0 if self.gatekeeper else 3, err='accepted\nsource=Notarized Developer ID'
                             if self.gatekeeper else 'rejected')
        if tool == 'xcrun' and argv[1] == 'stapler':
            return self.done(argv, 0 if self.stapled or argv[2] == 'staple' else 65)
        if tool == 'xcrun' and argv[1:3] == ['notarytool', 'submit']:
            return self.done(argv, 0 if self.notary == 'Accepted' else 1,
                             out=json.dumps(dict(id='submission-1', status=self.notary, message='done')))
        if tool == 'xcrun' and argv[1:3] == ['notarytool', 'log']:
            return self.done(argv, out=json.dumps(dict(issues=[dict(path='Game.app/Contents/MacOS/tool',
                                                                    message='The binary is not signed.')])))
        if tool == 'ditto':
            target = Path(argv[-1])
            if '-x' in argv:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.write_bytes(b'zip')
        return self.done(argv)

    def codesign(self, argv):
        path = relative(argv[-1])
        if '--force' in argv:
            sha1 = argv[argv.index('--sign') + 1]
            info = Path(argv[-1]) / 'Contents/Info.plist'
            identifier = (argv[argv.index('--identifier') + 1] if '--identifier' in argv else
                          plistlib.loads(info.read_bytes())['CFBundleIdentifier'] if info.is_file() else
                          Path(argv[-1]).stem)
            self.signatures[path] = dict(sha1=sha1, identifier=identifier, runtime='runtime' in argv,
                                         timestamp='--timestamp' in argv)
            return self.done(argv)
        signature = self.signatures.get(path)
        if '-r-' in argv:
            return self.done(argv, out=f'designated => identifier "{signature["identifier"]}" and anchor apple generic '
                                       f'and certificate leaf[subject.OU] = {TEAM}\n' if signature else '')
        if '-dvvv' in argv:
            if not signature:
                return self.done(argv, 1, err='code object is not signed at all')
            flags = 'flags=0x10000(runtime)' if signature['runtime'] else 'flags=0x0(none)'
            return self.done(argv, err=f'Identifier={signature["identifier"]}\nCDHash=hash-{signature["identifier"]}\n'
                                       f'Authority={NAMES[signature["sha1"]]}\nTeamIdentifier={TEAM}\n{flags}\n'
                                       + ('Timestamp=Dec 23, 2026\n' if signature['timestamp'] else ''))
        required = next((part[3:] for part in argv if part.startswith('-R=')), None)
        if required:
            identifier = re.search(r'identifier "([^"]+)"', required).group(1)
            certificate = re.search(r'certificate leaf = H"([0-9A-F]+)"', required)
            ok = signature and signature['identifier'] == identifier and (
                not certificate or certificate.group(1) == signature['sha1'])
            return self.done(argv, 0 if ok else 3)
        return self.done(argv)


def mac_app(root):
    app = root / 'Game.app'
    (app / 'Contents/MacOS').mkdir(parents=True)
    (app / 'Contents/Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier=APP, CFBundleExecutable='Game')))
    (app / 'Contents/MacOS/Game').write_bytes(MACHO)
    (app / 'Contents/MacOS/tool').write_bytes(MACHO)
    (app / 'Contents/MacOS/readme.txt').write_text('not code')
    framework = app / 'Contents/Frameworks/Engine.framework'
    (framework / 'Versions/A/Resources').mkdir(parents=True)
    (framework / 'Versions/A/Resources/Info.plist').write_bytes(plistlib.dumps(
        dict(CFBundleIdentifier=APP + '.engine', CFBundleExecutable='Engine')))
    (framework / 'Versions/A/Engine').write_bytes(MACHO)
    (framework / 'Versions/Current').symlink_to('A')
    (framework / 'Engine').symlink_to('Versions/Current/Engine')
    (framework / 'Resources').symlink_to('Versions/Current/Resources')
    (app / 'Contents/Frameworks/libsound.lto').write_bytes(MACHO)
    return app


class DeveloperIdTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.app = mac_app(self.root)
        self.values = signing.values({'apple.team': TEAM, 'apple.bundle_id': 'io.example.phone',
                                      'apple.xcodebuild_authentication': KEY,
                                      'apple.problems': ['iOS-only problems do not stop macOS signing.']})

    def test_status_names_what_is_missing(self):
        ready = signing.developer_id_status(self.values, run=FakeTools())
        self.assertEqual((ready['identity']['sha1'], ready['key']['id'], ready['problems']), (DEV_ID, 'K', []))
        bare = signing.developer_id_status(dict(self.values, authentication=[]), run=FakeTools(identities=[DEVELOPMENT]))
        self.assertEqual(len(bare['problems']), 2)
        self.assertIn('Developer ID Application', bare['problems'][0])
        self.assertIn('App Store Connect API key', bare['problems'][1])
        self.assertIn('Set the Apple team', signing.developer_id_status(dict(self.values, team=''), run=FakeTools())
                      ['problems'][0])

    def test_signing_goes_inside_out_with_runtime_timestamp_and_stable_identifiers(self):
        tools = FakeTools()
        rights = self.root / 'game.entitlements'
        rights.write_bytes(plistlib.dumps({'com.apple.security.cs.disable-library-validation': True}))
        result = signing.developer_id_sign(self.app, self.values, entitlements_file=rights, run=tools)
        # Loose files before sibling bundles; the framework's own executable is signed with it.
        self.assertEqual(result['signed'], ['Game.app/Contents/Frameworks/libsound.lto',
                                            'Game.app/Contents/MacOS/tool',
                                            'Game.app/Contents/Frameworks/Engine.framework', 'Game.app'])
        self.assertEqual(tools.signatures['Game.app/Contents/MacOS/tool']['identifier'], APP + '.tool')
        self.assertEqual(tools.signatures['Game.app/Contents/Frameworks/libsound.lto']['identifier'],
                         APP + '.libsound-lto')
        self.assertTrue(all(row['runtime'] and row['timestamp'] and row['sha1'] == DEV_ID
                            for row in tools.signatures.values()))
        app_call = next(argv for argv in tools.calls if argv[-1] == str(self.app) and '--force' in argv)
        self.assertIn(str(rights), app_call)
        report = signing.developer_id_verify(self.app, self.values, run=tools)
        self.assertEqual(report['problems'], [])
        self.assertEqual({row['path']: row['cdhash'] for row in report['code']}['Game.app'], 'hash-' + APP)
        tools.stapled = False
        self.assertEqual(signing.developer_id_verify(self.app, self.values, run=tools)['problems'],
                         ['No notarization ticket is stapled to it (stapler validate).'])

    def test_signing_refuses_without_a_certificate_or_with_get_task_allow(self):
        with self.assertRaisesRegex(signing.SigningError, 'Developer ID Application'):
            signing.developer_id_sign(self.app, self.values, run=FakeTools(identities=[DEVELOPMENT]))
        rights = self.root / 'debug.entitlements'
        rights.write_bytes(plistlib.dumps({'get-task-allow': True}))
        with self.assertRaisesRegex(signing.SigningError, 'get-task-allow'):
            signing.developer_id_sign(self.app, self.values, entitlements_file=rights, run=FakeTools())

    def test_verification_reports_missing_runtime_gatekeeper_and_ticket(self):
        tools = FakeTools(gatekeeper=False, stapled=False)
        signing.developer_id_sign(self.app, self.values, run=tools)
        tools.signatures['Game.app/Contents/MacOS/tool'].update(runtime=False, timestamp=False)
        report = signing.developer_id_verify(self.app, self.values, run=tools)
        text = ' '.join(report['problems'])
        for expected in ('tool: It lacks the hardened runtime', 'tool: It has no secure timestamp', 'Gatekeeper',
                         'stapler validate'):
            self.assertIn(expected, text)
        before = signing.developer_id_verify(self.app, self.values, notarized=False, run=tools)
        self.assertNotIn('Gatekeeper', ' '.join(before['problems']))

    def test_notarization_uses_the_managers_key_and_staples(self):
        tools = FakeTools()
        result = signing.notarize(self.app, self.values, run=tools)
        self.assertEqual(result, dict(id='submission-1', status='Accepted', stapled=['Game.app']))
        submit = next(argv for argv in tools.calls if argv[1:3] == ['notarytool', 'submit'])
        for argument in ('--key', '/keys/AuthKey_K.p8', '--key-id', 'K', '--issuer', 'I', '--wait'):
            self.assertIn(argument, submit)
        self.assertTrue(submit[3].endswith('Game.zip'))
        self.assertIn(['/usr/bin/xcrun', 'stapler', 'staple', str(self.app)], tools.calls)
        with self.assertRaisesRegex(signing.SigningError, 'Invalid.*The binary is not signed'):
            signing.notarize(self.app, self.values, run=FakeTools(notary='Invalid'))
        with self.assertRaisesRegex(signing.SigningError, 'API key'):
            signing.notarize(self.app, dict(self.values, authentication=[]), run=FakeTools())


class RequirementTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = mac_app(Path(folder.name))
        self.tools = FakeTools()
        signing.developer_id_sign(self.app, signing.values({'apple.team': TEAM}), run=self.tools)

    def items(self):
        return [(path, None) for path, _ in signing.mac_code(self.app)] + [(self.app, APP)]

    def test_requirements_pass_and_report_each_cdhash(self):
        report = signing.requirements(self.app, self.items(), TEAM, certificate=DEV_ID,
                                      cdhashes={'Game.app': 'hash-' + APP, APP + '.tool': 'hash-' + APP + '.tool'},
                                      run=self.tools)
        self.assertEqual(report['problems'], [])
        self.assertEqual(len(report['code']), 4)
        self.assertTrue(all(row['designated'].startswith('identifier "') for row in report['code']))
        checked = [argv for argv in self.tools.calls if any(part.startswith('-R=') for part in argv)]
        self.assertIn(f'-R={signing.requirement_for(APP, TEAM, DEV_ID)}', checked[-1])

    def test_another_certificate_identifier_or_cdhash_is_a_problem(self):
        report = signing.requirements(self.app, [(self.app, APP + '.other')], TEAM, certificate=DEVELOPMENT,
                                      cdhashes={'Game.app': 'recorded'}, run=self.tools)
        text = ' '.join(report['problems'])
        self.assertIn('another identifier', text)
        self.assertIn('does not satisfy', text)
        self.assertIn('not the recorded recorded', text)
        self.tools.signatures.pop('Game.app/Contents/MacOS/tool')
        unsigned = signing.requirements(self.app, self.items(), TEAM, run=self.tools)
        self.assertIn('Game.app/Contents/MacOS/tool: It is not signed.', unsigned['problems'])
        self.assertIn('No Apple team', signing.requirements(self.app, self.items(), '', run=self.tools)['problems'][0])

    def test_the_command_line_parses_recorded_hashes(self):
        self.assertEqual(signing._hashes(['Game.app=abc', 'io.example.game.tool=def']),
                         {'Game.app': 'abc', 'io.example.game.tool': 'def'})
        with self.assertRaises(signing.SigningError):
            signing._hashes(['abc'])


if __name__ == '__main__':
    unittest.main()
