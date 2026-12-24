# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Reusable App Store Connect signing and HTTP transport; no project destinations."""
import base64
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .providers import ProviderOutcomeUnknown
from .redaction import Redactor

API = 'https://api.appstoreconnect.apple.com'


# Apple names each downloaded API private key for its key ID.
KEY_FILE = re.compile(r'AuthKey_([A-Z0-9]{10})\.p8')
# The conventional settings: the account file (key ID, issuer ID, key path) and a key file override.
REFERENCE_FIELD, KEY_FIELD = 'auth.testflight_reference', 'auth.key_reference'


def key_file_id(path):
    """The key ID an Apple-named key file is for, or '' when its name doesn't say."""
    match = KEY_FILE.fullmatch(Path(str(path or '')).name)
    return match.group(1) if match else ''


def key_pair_problem(reference, key=''):
    """A sentence when a key file named for one key ID would sign for another, else ''.

    ``reference`` is the account file holding key_id, issuer_id and key_path; ``key`` is a
    separate key file setting that replaces key_path. App Store Connect rejects a token signed
    with another key's file ("Auth error", HTTP 401), so the pair must name one key.
    """
    if not reference:
        return ''
    try:
        auth = json.loads(Path(reference).expanduser().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return ''
    if not isinstance(auth, dict) or not isinstance(auth.get('key_id'), str):
        return ''
    key_id = auth['key_id']
    named = key_file_id(key)
    if named and named != key_id:
        own = auth.get('key_path') if key_file_id(auth.get('key_path')) == key_id else f'AuthKey_{key_id}.p8'
        return (f'{KEY_FIELD} is {Path(key).name}, the private key for key ID {named}, but {REFERENCE_FIELD} '
                f'({Path(reference).name}) is for key ID {key_id}. App Store Connect rejects a token signed with '
                f'another key\'s file ("Auth error"). Clear {KEY_FIELD} so the account\'s own key file is used, '
                f'or choose {Path(own).name}.')
    named = key_file_id(auth.get('key_path'))
    if not key and named and named != key_id:
        return (f'{Path(reference).name} names key ID {key_id} but its key_path is {Path(auth["key_path"]).name}, '
                f'the private key for key ID {named}. App Store Connect rejects a token signed with another key\'s '
                f'file ("Auth error"). Point key_path at AuthKey_{key_id}.p8, or set key_id to {named}.')
    return ''


class SigningDependencyError(ValueError):
    """The caller's provider environment lacks the optional signing dependency."""


def token(auth, now=None):
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, utils
    except ImportError:
        raise SigningDependencyError('Install cryptography in the provider environment for App Store Connect signing.') from None
    key = serialization.load_pem_private_key(Path(auth['key_path']).read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError('The App Store Connect key must be a P-256 EC private key.')
    now = int(time.time() if now is None else now)
    def encode(value):
        return base64.urlsafe_b64encode(value).rstrip(b'=')
    header = encode(json.dumps({'alg': 'ES256', 'kid': auth['key_id'], 'typ': 'JWT'}, separators=(',', ':')).encode())
    payload = encode(json.dumps({'iss': auth['issuer_id'], 'iat': now - 10, 'exp': now + 600,
                                 'aud': 'appstoreconnect-v1'}, separators=(',', ':')).encode())
    message = header + b'.' + payload
    r, s = utils.decode_dss_signature(key.sign(message, ec.ECDSA(hashes.SHA256())))
    return (message + b'.' + encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))).decode()


class LookupUnavailable(RuntimeError):
    """A read-only lookup may be retried within its existing polling deadline."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AppStoreConnectClient:
    def __init__(self, auth, *, token_factory=token):
        self.auth = auth
        self._token = token_factory
        self.opener = build_opener(NoRedirect())
        # Validate the key locally before an upload can start.
        self._token(auth)

    def request(self, method, path, *, params=None, body=None):
        url = path if path.startswith('https://') else API + path
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.netloc != 'api.appstoreconnect.apple.com' or not parsed.path.startswith('/v1/'):
            raise ValueError('Refusing an API URL outside App Store Connect.')
        if params:
            url += ('&' if parsed.query else '?') + urlencode(params)
        bearer = self._token(self.auth)
        request = Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                          headers={'Authorization': 'Bearer ' + bearer, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=30) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except HTTPError as error:
            # Log Apple's error descriptions, never JWTs or private-key material.
            try:
                errors = json.loads(error.read()).get('errors', [])
                detail = '; '.join(str(e.get('detail') or e.get('title') or e.get('code')) for e in errors)
            except (ValueError, AttributeError, TypeError):
                detail = 'See the App Store Connect build and beta review information.'
            detail = Redactor((bearer,))(detail)
            failure = LookupUnavailable if method.upper() in {'GET', 'HEAD'} and error.code in {429, 500, 502, 503, 504} else RuntimeError
            raise failure(f'App Store Connect HTTP {error.code}: {detail}') from None
        except (URLError, TimeoutError, OSError):
            if method.upper() not in {'GET', 'HEAD'}:
                raise ProviderOutcomeUnknown('App Store Connect outcome is unknown. Reconcile this operation before retrying; do not re-upload the build.') from None
            raise LookupUnavailable('Could not reach App Store Connect. Retry the lookup; do not re-upload the build.') from None

    def list(self, path, **params):
        result = self.request('GET', path, params=params)
        items = list(result['data'])
        seen = {path}
        while result.get('links', {}).get('next'):
            following = result['links']['next']
            if following in seen:
                raise RuntimeError('App Store Connect pagination repeated a page.')
            seen.add(following)
            result = self.request('GET', following)
            items.extend(result['data'])
        return items


def wait_for_processed_build(client, *, app_id, number, version, platform, timeout, interval,
                             validate=lambda build: None, progress=lambda: None,
                             sleep=time.sleep, clock=time.monotonic):
    """Poll one exact build; the caller validates its audience/expiry policy."""
    if timeout <= 0 or interval <= 0:
        raise ValueError('Build processing wait limits must be positive.')
    deadline = clock() + timeout
    while True:
        try:
            builds = client.list('/v1/builds', **{'filter[app]': app_id, 'filter[version]': number,
                                'filter[preReleaseVersion.version]': version,
                                'filter[preReleaseVersion.platform]': platform, 'limit': 200})
        except LookupUnavailable:
            # This is only a GET of the same exact build. Keep the original
            # deadline; authentication/policy failures and writes still stop.
            remaining = deadline - clock()
            if remaining <= 0:
                raise
            progress()
            sleep(min(interval, remaining))
            continue
        if len(builds) > 1:
            raise ValueError('Multiple builds match the exact app, platform, version and build number.')
        if builds:
            build = builds[0]
            attrs = build['attributes']
            validate(build)
            state = attrs['processingState']
            if state == 'VALID':
                return build
            if state != 'PROCESSING':
                raise ValueError('Apple build processing stopped with state ' + state + '.')
        remaining = deadline - clock()
        if remaining <= 0:
            raise RuntimeError('Apple is still processing this build. Run distribute again later; do not re-upload.')
        progress()
        sleep(min(interval, remaining))
