"""One signing identity for every build: the newest of its kind for the team, by SHA-1."""

import base64
import datetime
import hashlib
import subprocess
import unittest
from unittest import mock

from build_manager import apple_signing
from build_manager.buildkit import signing

TEAM = 'TEAM000001'


def der(tag, content):
    size = len(content)
    head = bytes([size]) if size < 0x80 else bytes([0x80 | ((size.bit_length() + 7) // 8)]) + size.to_bytes(
        (size.bit_length() + 7) // 8, 'big')
    return bytes([tag]) + head + content


def certificate(issued, team, serial):
    """A DER certificate with only what the helper reads: its validity and its subject OU."""
    stamp = issued.strftime('%y%m%d%H%M%SZ').encode()
    until = issued.replace(year=issued.year + 1).strftime('%y%m%d%H%M%SZ').encode()
    algorithm = der(0x30, der(0x06, bytes([0x2A, 0x86, 0x48, 0x86, 0xF7, 0x0D, 0x01, 0x01, 0x0B])) + der(0x05, b''))
    subject = der(0x30, der(0x31, der(0x30, der(0x06, bytes([0x55, 0x04, 0x0B])) + der(0x0C, team.encode()))))
    tbs = der(0x30, der(0xA0, der(0x02, b'\x02')) + der(0x02, bytes([serial])) + algorithm + der(0x30, b'') +
              der(0x30, der(0x17, stamp) + der(0x17, until)) + subject)
    return der(0x30, tbs + algorithm + der(0x03, b'\x00'))


OLD = certificate(datetime.datetime(2026, 10, 14, 2, 26, 35), TEAM, 1)
NEW = certificate(datetime.datetime(2026, 12, 24, 3, 12, 53), TEAM, 2)
OTHER = certificate(datetime.datetime(2026, 12, 30), 'TEAM000002', 3)
SHA = {name: hashlib.sha1(data).hexdigest().upper() for name, data in (('old', OLD), ('new', NEW), ('other', OTHER))}


def fake(certificates=(OLD, NEW, OTHER)):
    def run(argv, **options):
        if argv[1] == 'find-identity':
            # The old certificate is listed first, as the keychain happens to list it.
            names = {SHA['old']: 'Apple Development: Person (PERSON0001)', SHA['new']: 'Apple Development: Person (PERSON0001)',
                     SHA['other']: 'Apple Development: Person (PERSON0001)'}
            listing = ''.join(f'  {i}) {hashlib.sha1(data).hexdigest().upper()} "{names[hashlib.sha1(data).hexdigest().upper()]}"\n'
                              for i, data in enumerate(certificates, 1))
            return subprocess.CompletedProcess(argv, 0, listing, '')
        if argv[1] == 'find-certificate':
            pem = ''.join(f'SHA-256 hash: X\nSHA-1 hash: {hashlib.sha1(data).hexdigest().upper()}\n-----BEGIN CERTIFICATE-----\n'
                          f'{base64.b64encode(data).decode()}\n-----END CERTIFICATE-----\n' for data in certificates)
            return subprocess.CompletedProcess(argv, 0, pem, '')
        raise AssertionError(argv)
    return run


class IdentityTests(unittest.TestCase):
    def test_certificate_facts_read_the_team_and_issue_date(self):
        self.assertEqual(signing.certificate_facts(NEW),
                         dict(team=TEAM, issued=datetime.datetime(2026, 12, 24, 3, 12, 53, tzinfo=datetime.timezone.utc)))
        self.assertEqual(signing.certificate_facts(b'not a certificate'), {})

    def test_the_newest_identity_of_the_team_is_chosen_with_or_without_a_profile(self):
        run = fake()
        # The name carries the person's ID, not the team's: the certificate's OU decides.
        self.assertEqual(signing.identity(team=TEAM, run=run)[0], SHA['new'])
        self.assertEqual(signing.identity(team='TEAM000002', run=run)[0], SHA['other'])
        both = dict(DeveloperCertificates=[OLD, NEW])
        self.assertEqual(signing.identity(both, run=run)[0], SHA['new'])
        self.assertEqual(signing.identity(dict(DeveloperCertificates=[OLD]), run=run)[0], SHA['old'])
        with self.assertRaisesRegex(signing.SigningError, 'No Apple Development identity for team TEAM000003'):
            signing.identity(team='TEAM000003', run=run)

    def test_a_profile_without_the_newest_certificate_is_named_with_its_fix(self):
        run = fake()
        stale = dict(DeveloperCertificates=[OLD], IsXcodeManaged=True)
        gap = signing.newest_identity_gap(stale, purpose='development', team=TEAM, run=run)
        self.assertIn(SHA['new'][:8], gap)
        self.assertIn('regenerate', gap)
        self.assertIn('Apple Developer site', signing.newest_identity_gap(dict(DeveloperCertificates=[OLD]),
                                                                          purpose='development', team=TEAM, run=run))
        self.assertEqual(signing.newest_identity_gap(dict(DeveloperCertificates=[OLD, NEW]), purpose='development',
                                                     team=TEAM, run=run), '')

    def test_a_profile_without_the_newest_certificate_needs_a_refresh(self):
        declared = dict(bundle_id='io.example.game', icloud=False, entitlements=(), app_groups=())
        row = dict(uuid='AAAA', udids=[], all_devices=True, flags=[], app_groups=[], certificates=[SHA['old']])
        resolved = dict(profile='AAAA', team=TEAM, icloud_container='')
        with mock.patch.object(apple_signing, 'newest_certificate', return_value=SHA['new']):
            self.assertEqual(apple_signing.needs_refresh(declared, resolved, [], [row]), 'certificate')
            self.assertEqual(apple_signing.needs_refresh(declared, resolved, [], [dict(row, certificates=[SHA['new']])]),
                             '')


if __name__ == '__main__':
    unittest.main()
