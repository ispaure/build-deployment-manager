# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Sign an unsigned iOS app on this Mac with the project's Apple development signing.

    python -m build_manager.apple_resign UNSIGNED.zip|App.app SIGNED.zip

For apps built where the signing identity must not go, such as the macOS build
machine that runs an older Xcode: the build there stays unsigned
(CODE_SIGNING_ALLOWED=NO) and this step signs the result here. The settings
come from BUILD_MANAGER_SETTINGS, as every command step receives them
(`apple.team`, `apple.bundle_id`, `apple.profile`, `apple.problems`; see
apple_signing). The devices the profile must cover come from
BUILD_MANAGER_IOS_DEVICES.

The profile Xcode's automatic signing resolved is embedded, its entitlements
are applied (the app ID made exact, wildcard values dropped), nested code is
signed inside out with the profile's own development certificate from the
login keychain, and the result is verified before it is zipped.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from .apple_signing import PROFILE_DIRECTORIES

IDENTITY = re.compile(r'^\s*\d+\)\s+([0-9A-F]{40})\s+"([^"]+)"', re.MULTILINE)
NESTED = ('*.dylib', '*.framework', '*.appex')


def settings():
    values = json.loads(os.environ.get('BUILD_MANAGER_SETTINGS') or '{}')
    problems = values.get('apple.problems') or []
    if problems:
        raise ValueError('Apple signing is not ready: ' + '; '.join(map(str, problems)))
    team, bundle, profile = (values.get('apple.' + key) or '' for key in ('team', 'bundle_id', 'profile'))
    if not (team and bundle and profile):
        raise ValueError('Set the Apple team in the project\'s Apple signing settings first.')
    return team, bundle, profile


def decode_profile(path):
    data = subprocess.check_output(['/usr/bin/security', 'cms', '-D', '-i', str(path)], stderr=subprocess.DEVNULL)
    return plistlib.loads(data)


def find_profile(uuid, home=None):
    """(path, contents) of the installed profile with this UUID."""
    for directory in PROFILE_DIRECTORIES:
        for path in sorted((Path(home or Path.home()) / directory).glob('*.mobileprovision')):
            try:
                data = decode_profile(path)
            except (OSError, subprocess.CalledProcessError, plistlib.InvalidFileException):
                continue
            if data.get('UUID') == uuid:
                return path, data
    raise ValueError('The development profile ' + uuid + ' is not installed on this Mac.')


def identity(profile):
    """The SHA-1 of a valid signing identity in the keychain whose certificate the profile names."""
    allowed = {hashlib.sha1(bytes(certificate)).hexdigest().upper() for certificate in profile.get('DeveloperCertificates', [])}
    listing = subprocess.check_output(['/usr/bin/security', 'find-identity', '-v', '-p', 'codesigning'], text=True)
    for sha1, name in IDENTITY.findall(listing):
        if sha1 in allowed:
            return sha1, name
    raise ValueError('None of the profile\'s development certificates is in this Mac\'s keychain with its private key.')


def entitlements(profile, team, bundle):
    """The profile's entitlements for exactly this app: no wildcard values, the exact app ID."""
    granted = dict(profile.get('Entitlements', {}))
    prefix = (profile.get('ApplicationIdentifierPrefix') or [team])[0]
    application = granted.get('application-identifier', '')
    if application not in (f'{prefix}.{bundle}', f'{prefix}.*'):
        raise ValueError('The profile is for ' + application + ', not ' + bundle + '.')
    result = {}
    for key, value in granted.items():
        if key == 'keychain-access-groups':
            result[key] = [f'{prefix}.{bundle}' if group == f'{prefix}.*' else group for group in value]
        elif isinstance(value, str) and '*' in value or isinstance(value, list) and any('*' in str(v) for v in value):
            continue  # a wildcard grant is not an entitlement an app can carry
        else:
            result[key] = value
    result['application-identifier'] = f'{prefix}.{bundle}'
    result['com.apple.developer.team-identifier'] = team
    return result


def unpack(package, directory):
    package = Path(package)
    if package.is_dir() and package.suffix == '.app':
        target = Path(directory) / package.name
        shutil.copytree(package, target, symlinks=True)
        return target
    subprocess.run(['/usr/bin/ditto', '-x', '-k', '--norsrc', '--noextattr', '--noqtn', str(package), str(directory)],
                   check=True)
    apps = [path for path in (*Path(directory).glob('*.app'), *Path(directory).glob('Payload/*.app')) if path.is_dir()]
    if len(apps) != 1:
        raise ValueError('The package must contain exactly one app.')
    return apps[0]


def sign(path, sha1, entitlements_file=None):
    argv = ['/usr/bin/codesign', '--force', '--sign', sha1, '--timestamp=none', '--generate-entitlement-der']
    if entitlements_file:
        argv += ['--entitlements', str(entitlements_file)]
    subprocess.run([*argv, str(path)], check=True)


def resign(package, output, *, devices=()):
    team, bundle, uuid = settings()
    profile_path, profile = find_profile(uuid)
    covered = {udid.replace('-', '').casefold() for udid in profile.get('ProvisionedDevices', [])}
    missing = [udid for udid in devices if udid.replace('-', '').casefold() not in covered]
    if missing and not profile.get('ProvisionsAllDevices'):
        raise ValueError('The development profile does not cover: ' + ', '.join(missing) + '.')
    sha1, name = identity(profile)
    granted = entitlements(profile, team, bundle)
    with TemporaryDirectory(prefix='build-manager-resign-') as directory:
        app = unpack(package, Path(directory) / 'app')
        info = plistlib.loads((app / 'Info.plist').read_bytes())
        if info.get('CFBundleIdentifier') != bundle:
            raise ValueError('The app is ' + str(info.get('CFBundleIdentifier')) + ', but the signing settings are for '
                             + bundle + '.')
        if info.get('DTPlatformName', 'iphoneos') != 'iphoneos':
            raise ValueError('The app was not built for iOS devices.')
        shutil.copy2(profile_path, app / 'embedded.mobileprovision')
        # Inside out: the deepest nested code first, the app last with the entitlements.
        nested = sorted({path for pattern in NESTED for path in app.rglob(pattern)}, key=lambda p: -len(p.parts))
        for path in nested:
            sign(path, sha1)
        entitlements_file = Path(directory) / 'entitlements.plist'
        entitlements_file.write_bytes(plistlib.dumps(granted))
        sign(app, sha1, entitlements_file)
        subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True)
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.unlink(missing_ok=True)
        subprocess.run(['/usr/bin/ditto', '-c', '-k', '--norsrc', '--noextattr', '--noqtn', '--keepParent',
                        str(app), str(output)], check=True)
    print(f'Signed {bundle} with {name} and profile {uuid} into {output}.', flush=True)
    return dict(bundle_id=bundle, team=team, profile=uuid, identity=name, nested=len(nested))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('package', type=Path, help='the unsigned .app, or a ZIP holding it')
    parser.add_argument('output', type=Path, help='the signed app, zipped')
    args = parser.parse_args(argv)
    devices = json.loads(os.environ.get('BUILD_MANAGER_IOS_DEVICES') or '[]')
    resign(args.package, args.output, devices=devices)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
