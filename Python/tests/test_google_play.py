# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Google Play internal testing: edit lifecycle, draft-app fallback, upload-key signing."""
import base64
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError
import zipfile

from build_manager import google_play
from build_manager.providers import ProviderOutcomeUnknown


class FakeResponse(BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakePlay:
    """Records requests and answers like the Play Developer API."""

    def __init__(self, *, draft_app=False, commit_error=None):
        self.requests = []
        self.draft_app = draft_app
        self.commit_error = commit_error

    def open(self, request, timeout):
        url, method = request.full_url, request.get_method()
        body = request.data
        self.requests.append((method, url.split('/applications/')[-1], body))
        if method == 'POST' and url.endswith('/edits'):
            return FakeResponse(b'{"id": "e1"}')
        if url.endswith('/bundles?uploadType=media'):
            assert request.get_header('Content-type') == 'application/octet-stream'
            return FakeResponse(b'{"versionCode": 145, "sha256": "abc"}')
        if method == 'PUT':
            if self.draft_app and json.loads(body)['releases'][0]['status'] != 'draft':
                raise HTTPError(url, 400, 'bad', {}, BytesIO(json.dumps({'error': {
                    'message': 'Only releases with status draft may be created on draft app.'}}).encode()))
            return FakeResponse(body)
        if url.endswith(':commit'):
            if self.commit_error:
                raise self.commit_error
            return FakeResponse(b'{"id": "e1"}')
        if method == 'DELETE':
            return FakeResponse(b'')
        if url.endswith('/tracks'):
            return FakeResponse(b'{"tracks": [{"track": "internal", "releases": [{"versionCodes": ["144"]}]}]}')
        raise AssertionError(f'unexpected {method} {url}')


def client(fake):
    return google_play.PlayClient({}, 'io.example.app', opener=fake, token='t')


class PlayClientTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bundle = Path(folder.name) / 'app.aab'
        self.bundle.write_bytes(b'bundle')

    def test_upload_releases_to_internal_track_and_commits(self):
        fake = FakePlay()
        result = client(fake).upload(self.bundle, notes='Try the editor')
        self.assertEqual(result, {'package': 'io.example.app', 'track': 'internal', 'versionCode': 145,
                                  'status': 'completed', 'sha256': 'abc'})
        methods = [(m, path) for m, path, _ in fake.requests]
        self.assertEqual(methods, [
            ('POST', 'io.example.app/edits'),
            ('POST', 'io.example.app/edits/e1/bundles?uploadType=media'),
            ('PUT', 'io.example.app/edits/e1/tracks/internal'),
            ('POST', 'io.example.app/edits/e1:commit')])
        self.assertEqual(fake.requests[1][2], b'bundle')
        track = json.loads(fake.requests[2][2])
        self.assertEqual(track['releases'][0]['versionCodes'], ['145'])
        self.assertEqual(track['releases'][0]['releaseNotes'], [{'language': 'en-US', 'text': 'Try the editor'}])

    def test_draft_app_falls_back_to_a_draft_release(self):
        fake = FakePlay(draft_app=True)
        result = client(fake).upload(self.bundle, notes='n')
        self.assertEqual(result['status'], 'draft')
        self.assertEqual(fake.requests[-1][1], 'io.example.app/edits/e1:commit')

    def test_failed_release_discards_the_edit(self):
        fake = FakePlay()
        original = fake.open

        def reject(request, timeout):
            if request.get_method() == 'PUT':
                raise HTTPError(request.full_url, 403, 'no', {}, BytesIO(b'{"error": {"message": "denied"}}'))
            return original(request, timeout)
        fake.open = reject
        with self.assertRaisesRegex(google_play.PlayError, '403: denied'):
            client(fake).upload(self.bundle, notes='n')
        self.assertEqual(fake.requests[-1][:2], ('DELETE', 'io.example.app/edits/e1'))

    def test_unanswered_commit_is_an_unknown_outcome(self):
        with self.assertRaises(ProviderOutcomeUnknown):
            client(FakePlay(commit_error=URLError('timed out'))).upload(self.bundle, notes='n')

    def test_check_reads_tracks_and_discards_its_edit(self):
        fake = FakePlay()
        self.assertEqual(client(fake).tracks()[0]['track'], 'internal')
        self.assertEqual(fake.requests[-1][0], 'DELETE')


class ProviderPolicyTests(unittest.TestCase):
    def test_play_uploads_follow_the_tester_upload_policy(self):
        import sys
        from build_manager import Phase, Plan
        from build_manager.providers import CAPABILITIES, require_provider
        from build_manager.workflows import apply_start_review_policy
        require_provider('google-play')
        self.assertEqual(CAPABILITIES['google-play'].credential_reference_kinds, ('protected-file',))
        upload = Phase('google-play', (sys.executable, '-c', 'pass'), '.', effect='upload', provider='google-play')
        self.assertTrue(upload.approval_required)
        plan = apply_start_review_policy(Plan('fixture', 'deliver', {}, (upload,), '.'))
        self.assertFalse(plan.phases[0].approval_required)
        with self.assertRaisesRegex(ValueError, 'may omit'):
            Phase('publish', (sys.executable, '-c', 'pass'), '.', effect='publish', provider='google-play',
                  approval_required=False)


class AssertionTests(unittest.TestCase):
    def test_service_account_assertion_verifies_with_its_key(self):
        try:
            import cryptography  # noqa: F401  Provider environments install it; the manager's own may not.
        except ImportError:
            self.skipTest('cryptography is not installed.')
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        account = {'client_email': 'ci@example.iam.gserviceaccount.com', 'private_key': pem,
                   'token_uri': 'https://oauth2.googleapis.com/token'}
        token = google_play.assertion(account, now=1000)
        header, claims, signature = token.split('.')
        pad = lambda part: base64.urlsafe_b64decode(part + '=' * (-len(part) % 4))
        key.public_key().verify(pad(signature), f'{header}.{claims}'.encode(), padding.PKCS1v15(), hashes.SHA256())
        self.assertEqual(json.loads(pad(claims)), {
            'iss': account['client_email'], 'scope': google_play.SCOPE, 'aud': account['token_uri'],
            'iat': 1000, 'exp': 4600})

    def test_non_service_account_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'key.json'
            path.write_text('{"type": "authorized_user"}')
            with self.assertRaisesRegex(google_play.PlayError, 'not a Google service account'):
                google_play.load_service_account(path)


class SigningTests(unittest.TestCase):
    def setUp(self):
        try:
            self.java = google_play.java_home()
        except google_play.PlayError:
            self.skipTest('No JDK on this machine.')
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_sign_creates_one_upload_key_and_reuses_it(self):
        unsigned = self.root / 'app-release.aab'
        with zipfile.ZipFile(unsigned, 'w') as bundle:
            bundle.writestr('base/manifest/AndroidManifest.xml', b'manifest')
        credentials = self.root / 'credentials'
        with mock.patch('sys.stderr'):
            first = google_play.sign('io.example.app', unsigned, self.root / 'out/a.aab',
                                     credentials=credentials, java=self.java)
        key = (credentials / 'io.example.app/play-upload.p12').read_bytes()
        google_play.sign('io.example.app', unsigned, self.root / 'out/b.aab', credentials=credentials, java=self.java)
        self.assertEqual((credentials / 'io.example.app/play-upload.p12').read_bytes(), key)
        with zipfile.ZipFile(first) as bundle:
            self.assertIn('META-INF/UPLOAD.RSA', bundle.namelist())
        self.assertEqual((credentials / 'io.example.app/play-upload.json').stat().st_mode & 0o777, 0o600)

    def test_missing_keystore_with_a_record_is_not_replaced(self):
        folder = self.root / 'io.example.app'
        folder.mkdir()
        (folder / 'play-upload.json').write_text('{"password": "x"}')
        with self.assertRaisesRegex(google_play.PlayError, 'Restore it from backup'):
            google_play.upload_key('io.example.app', credentials=self.root, java=self.java)


if __name__ == '__main__':
    unittest.main()
