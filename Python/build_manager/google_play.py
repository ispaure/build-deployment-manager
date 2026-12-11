# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Google Play internal testing: upload-key signing and the Play Developer API.

Projects build an unsigned release bundle (Gradle bundleRelease), then:

    python -m build_manager.google_play sign --package io.example.app --aab app-release.aab --output app.aab
    python -m build_manager.google_play upload --package io.example.app --aab app.aab --notes "What to test"
    python -m build_manager.google_play check --package io.example.app

Credentials live outside every checkout, under CREDENTIALS:
  google-play/service-account.json  one key for the Play developer account
  <package>/play-upload.p12          the app's upload key, created on first sign
  <package>/play-upload.json         its generated password; back both up
"""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener

from .providers import ProviderOutcomeUnknown

CREDENTIALS = Path.home() / 'Library/Application Support/BuildDeploymentManager/credentials'
SERVICE_ACCOUNT = CREDENTIALS / 'google-play/service-account.json'
API = 'https://androidpublisher.googleapis.com/androidpublisher/v3/applications/'
UPLOAD = 'https://androidpublisher.googleapis.com/upload/androidpublisher/v3/applications/'
SCOPE = 'https://www.googleapis.com/auth/androidpublisher'
BRIEFCASE_JAVA = Path.home() / 'Library/Caches/org.beeware.briefcase/tools/java17/Contents/Home'
KEY_ALIAS = 'upload'
PASSWORD_VARIABLE = 'PLAY_UPLOAD_STORE_PASSWORD'
DRAFT_APP = 'Only releases with status draft may be created on draft app'


class PlayError(RuntimeError):
    pass


def _encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b'=')


def assertion(account, now=None):
    """Service-account JWT exchanged for an OAuth access token (RFC 7523)."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except ImportError:
        raise PlayError('Install cryptography in the provider environment for Google Play signing.') from None
    key = serialization.load_pem_private_key(account['private_key'].encode(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise PlayError('The Google Play service account key must be RSA.')
    now = int(time.time() if now is None else now)
    header = _encode(json.dumps({'alg': 'RS256', 'typ': 'JWT', 'kid': account.get('private_key_id', '')},
                                separators=(',', ':')).encode())
    claims = _encode(json.dumps({'iss': account['client_email'], 'scope': SCOPE, 'aud': account['token_uri'],
                                 'iat': now, 'exp': now + 3600}, separators=(',', ':')).encode())
    message = header + b'.' + claims
    return (message + b'.' + _encode(key.sign(message, padding.PKCS1v15(), hashes.SHA256()))).decode()


def load_service_account(path=SERVICE_ACCOUNT):
    path = Path(path).expanduser()
    if not path.is_file():
        raise PlayError(f'No Google Play service account key at {path}. See the Play setup guide.')
    account = json.loads(path.read_text())
    if account.get('type') != 'service_account' or not {'client_email', 'private_key', 'token_uri'} <= account.keys():
        raise PlayError(f'{path} is not a Google service account JSON key.')
    return account


class PlayClient:
    """One edit per call: Play applies nothing until the edit is committed."""

    def __init__(self, account, package, *, opener=None, token=None):
        self.account = account
        self.package = package
        self.opener = opener or build_opener()
        self._token = token

    def _send(self, request, timeout=120):
        try:
            with self.opener.open(request, timeout=timeout) as response:
                body = response.read()
        except HTTPError as error:
            detail = error.read().decode(errors='replace')
            try:
                detail = json.loads(detail)['error']['message']
            except (ValueError, KeyError, TypeError):
                pass
            raise PlayError(f'Google Play {error.code}: {detail}') from None
        return json.loads(body) if body else {}

    def token(self):
        if self._token is None:
            form = urlencode({'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
                              'assertion': assertion(self.account)}).encode()
            request = Request(self.account['token_uri'], data=form, method='POST',
                              headers={'Content-Type': 'application/x-www-form-urlencoded'})
            self._token = self._send(request, timeout=60)['access_token']
        return self._token

    def call(self, method, path, *, body=None, data=None, upload=False, timeout=120):
        base = UPLOAD if upload else API
        url = base + quote(self.package) + path
        headers = {'Authorization': 'Bearer ' + self.token()}
        if upload:
            url += '?uploadType=media'
            headers['Content-Type'] = 'application/octet-stream'
        elif body is not None:
            data = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        return self._send(Request(url, data=data, method=method, headers=headers), timeout=timeout)

    def edit(self):
        return self.call('POST', '/edits', body={})['id']

    def tracks(self):
        edit = self.edit()
        try:
            return self.call('GET', f'/edits/{edit}/tracks').get('tracks', [])
        finally:
            self.call('DELETE', f'/edits/{edit}')

    def upload(self, bundle, *, notes, track='internal', language='en-US'):
        """Upload a signed bundle and release it to a testing track. Returns the release record."""
        bundle = Path(bundle)
        edit = self.edit()
        try:
            uploaded = self.call('POST', f'/edits/{edit}/bundles', data=bundle.read_bytes(),
                                 upload=True, timeout=1800)
            code = str(uploaded['versionCode'])
            release = {'versionCodes': [code], 'status': 'completed'}
            if notes:
                release['releaseNotes'] = [{'language': language, 'text': notes[:500]}]
            try:
                self.call('PUT', f'/edits/{edit}/tracks/{track}', body={'track': track, 'releases': [release]})
            except PlayError as error:
                # Until the app's first release is rolled out in Play Console, the API may only make drafts.
                if DRAFT_APP not in str(error):
                    raise
                release['status'] = 'draft'
                self.call('PUT', f'/edits/{edit}/tracks/{track}', body={'track': track, 'releases': [release]})
        except BaseException:
            try:
                self.call('DELETE', f'/edits/{edit}')
            except (PlayError, URLError, OSError):
                pass
            raise
        try:
            self.call('POST', f'/edits/{edit}:commit')
        except (URLError, OSError, TimeoutError) as error:
            raise ProviderOutcomeUnknown(
                f'Commit of Play edit {edit} did not answer; check the {track} track in Play Console '
                'before uploading again.') from error
        return {'package': self.package, 'track': track, 'versionCode': int(code),
                'status': release['status'], 'sha256': uploaded.get('sha256')}


# Upload key signing

def java_home():
    for candidate in (os.environ.get('JAVA_HOME'), BRIEFCASE_JAVA):
        if candidate and (Path(candidate) / 'bin/jarsigner').is_file():
            return Path(candidate)
    raise PlayError('No JDK found. Set JAVA_HOME, or build once with Briefcase to install its JDK.')


def upload_key(package, *, credentials=CREDENTIALS, java=None):
    """Return the app's upload keystore and password, creating them on first use."""
    folder = Path(credentials) / package
    keystore, record = folder / 'play-upload.p12', folder / 'play-upload.json'
    if record.exists():
        if not keystore.is_file():
            raise PlayError(f'{keystore} is missing. Restore it from backup; Play rejects bundles from a new key '
                            'until you request an upload key reset.')
        return keystore, json.loads(record.read_text())['password']
    if keystore.exists():
        raise PlayError(f'{record} is missing. Restore it from backup before signing.')
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    password = secrets.token_urlsafe(32)
    # Save the password before generating so an interruption cannot orphan a key.
    record.write_text(json.dumps({'password': password, 'alias': KEY_ALIAS}) + '\n')
    record.chmod(0o600)
    java = Path(java or java_home())
    subprocess.run([str(java / 'bin/keytool'), '-genkeypair', '-noprompt', '-keystore', str(keystore),
                    '-storetype', 'PKCS12', '-alias', KEY_ALIAS, '-storepass:env', PASSWORD_VARIABLE,
                    '-keyalg', 'RSA', '-keysize', '4096', '-validity', '10000',
                    '-dname', f'CN={package} upload'],
                   env=os.environ | {PASSWORD_VARIABLE: password}, check=True)
    keystore.chmod(0o600)
    print(f'Created the Play upload key {keystore}. Back up {folder} securely.', file=sys.stderr, flush=True)
    return keystore, password


def sign(package, unsigned, output, *, credentials=CREDENTIALS, java=None):
    java = Path(java or java_home())
    keystore, password = upload_key(package, credentials=credentials, java=java)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ | {PASSWORD_VARIABLE: password}
    with tempfile.TemporaryDirectory(prefix='.play-sign-', dir=output.parent) as staging:
        staged = Path(staging) / output.name
        shutil.copyfile(unsigned, staged)
        subprocess.run([str(java / 'bin/jarsigner'), '-keystore', str(keystore), '-storetype', 'PKCS12',
                        '-storepass:env', PASSWORD_VARIABLE, '-sigalg', 'SHA256withRSA', '-digestalg', 'SHA-256',
                        str(staged), KEY_ALIAS], env=env, check=True, stdout=subprocess.DEVNULL)
        # Upload keys are self-signed, so -strict would reject the chain; Play trusts the key it registered.
        verified = subprocess.run([str(java / 'bin/jarsigner'), '-verify', str(staged)],
                                  env=env, check=True, capture_output=True, text=True).stdout
        if 'jar verified.' not in verified:
            raise PlayError('jarsigner could not verify the signed bundle.')
        staged.replace(output)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('sign', 'upload', 'check'):
        command = commands.add_parser(name)
        command.add_argument('--package', required=True)
        if name != 'check':
            command.add_argument('--aab', type=Path, required=True)
        if name == 'sign':
            command.add_argument('--output', type=Path, required=True)
        else:
            command.add_argument('--service-account', type=Path, default=SERVICE_ACCOUNT)
        if name == 'upload':
            notes = command.add_mutually_exclusive_group(required=True)
            notes.add_argument('--notes')
            notes.add_argument('--notes-file', type=Path, help='Release notes in a file; may be empty')
            command.add_argument('--track', default='internal')
    args = parser.parse_args(argv)
    try:
        if args.command == 'sign':
            print(sign(args.package, args.aab, args.output))
            return 0
        client = PlayClient(load_service_account(args.service_account), args.package)
        if args.command == 'check':
            result = {'package': args.package,
                      'tracks': {t['track']: [r.get('versionCodes') for r in t.get('releases', [])]
                                 for t in client.tracks()}}
        else:
            notes = args.notes if args.notes is not None else args.notes_file.read_text(encoding='utf-8').strip()
            result = client.upload(args.aab, notes=notes, track=args.track)
        print(json.dumps(result, indent=2))
        if result.get('status') == 'draft':
            print('Play saved a draft: finish app setup in Play Console and roll this release out once; '
                  'later uploads release directly.', file=sys.stderr)
        return 0
    except (PlayError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
