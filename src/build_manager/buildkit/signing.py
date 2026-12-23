# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Apple code signing for build steps, from the project's Manager signing settings.

The Manager resolves a project's ``apple_signing`` declaration into the values every build
receives: command projects as ``apple.*`` keys in ``BUILD_MANAGER_SETTINGS``, bridge projects
as ``apple_signing`` in each request (the same keys without the prefix). Those values name the
team, the app's bundle ID and development profile, its extension and watch ``targets`` with
their own profiles, App Groups, keychain groups, the installed App Store ``distribution``
profiles, the App Store Connect key arguments, and any ``problems``. This module turns them into
what a build needs, so no project looks up profiles, identities or teams itself:

    python -m build_manager.buildkit.signing xcodebuild-args [--distribution]
    python -m build_manager.buildkit.signing export-options OUTPUT.plist [--automatic]
    python -m build_manager.buildkit.signing resign PACKAGE OUTPUT [--distribution] [--entitlements FILE]
    python -m build_manager.buildkit.signing verify PACKAGE [--distribution]
    python -m build_manager.buildkit.signing identity [--distribution | --developer-id] [--profile UUID]

``PACKAGE`` is an .app folder, or a ZIP or IPA holding one. ``OUTPUT`` ending in ``.ipa`` is
written as ``Payload/App.app``; ``.zip`` keeps the app at the top; ``.app`` is a folder. Each
command prints one JSON line. Problems the Manager reported stop every command but ``verify``
and ``identity``, which only read.

xcodebuild applies command-line build settings to every target, so the app and each target get
their bundle ID and profile through variables instead: ``BUILD_MANAGER_BUNDLE_ID`` and
``BUILD_MANAGER_BUNDLE_ID_<NAME>`` (the target's name in capitals), and with ``--distribution``
``BUILD_MANAGER_PROFILE`` and ``BUILD_MANAGER_PROFILE_<NAME>``. The project's build settings
reference them, for example ``PRODUCT_BUNDLE_IDENTIFIER = $(BUILD_MANAGER_BUNDLE_ID_WIDGET)``.

Re-signing signs inside out: in each bundle its frameworks and dylibs first, then each nested
app extension or watch app with its own profile and entitlements, then the app. Entitlements are
those the project asked for, each checked against the profile: the app ID, team, get-task-allow
or beta-reports-active as the profile sets them, the declared capabilities, App Groups, keychain
groups and iCloud container. ``--entitlements FILE`` adds keys (such as ``aps-environment``) that
must also be in the profile.
"""
import argparse
from contextlib import contextmanager
import datetime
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

SETTINGS = 'BUILD_MANAGER_SETTINGS'
DEVICES = 'BUILD_MANAGER_IOS_DEVICES'
PROFILE_DIRECTORIES = ('Library/Developer/Xcode/UserData/Provisioning Profiles',
                       'Library/MobileDevice/Provisioning Profiles')
IDENTITY = re.compile(r'^\s*\d+\)\s+([0-9A-F]{40})\s+"([^"]+)"', re.MULTILINE)
CERTIFICATES = {'development': 'Apple Development', 'distribution': 'Apple Distribution',
                'developer-id': 'Developer ID Application'}
# Older certificate names still found in keychains.
LEGACY_CERTIFICATES = {'development': 'iPhone Developer', 'distribution': 'iPhone Distribution'}
APP_GROUPS = 'com.apple.security.application-groups'
KEYCHAIN_GROUPS = 'keychain-access-groups'
CONTAINERS = 'com.apple.developer.icloud-container-identifiers'
SERVICES = 'com.apple.developer.icloud-services'
ENVIRONMENT = 'com.apple.developer.icloud-container-environment'
UBIQUITY = 'com.apple.developer.ubiquity-container-identifiers'
NESTED_CODE = ('*.framework', '*.dylib')
NESTED_BUNDLES = ('PlugIns/*.appex', 'Extensions/*.appex', 'Watch/*.app')


class SigningError(ValueError):
    pass


# ---- the Manager's values -------------------------------------------------------------------

def values(source=None, *, environment=None):
    """The resolved signing values: a bridge request's ``apple_signing``, or ``apple.*`` settings.

    ``source`` may be either mapping; by default the settings come from BUILD_MANAGER_SETTINGS.
    """
    if source is None:
        environment = os.environ if environment is None else environment
        source = json.loads(environment.get(SETTINGS) or '{}')
    if not isinstance(source, dict):
        raise SigningError('Signing values must be a JSON object.')
    if any(key.startswith('apple.') for key in source):
        source = {key[len('apple.'):]: value for key, value in source.items() if key.startswith('apple.')}
    result = dict(team=source.get('team') or '', bundle_id=source.get('bundle_id') or '',
                  profile=source.get('profile') or '', icloud_container=source.get('icloud_container') or '',
                  entitlements=list(source.get('entitlements') or ()), app_groups=list(source.get('app_groups') or ()),
                  keychain_groups=list(source.get('keychain_groups') or ()),
                  targets=[dict(row) for row in source.get('targets') or () if isinstance(row, dict)],
                  distribution=dict(source.get('distribution') or {}),
                  authentication=list(source.get('xcodebuild_authentication') or ()),
                  problems=[str(problem) for problem in source.get('problems') or ()])
    return result


def require_ready(signing):
    if signing['problems']:
        raise SigningError('Apple signing is not ready: ' + '; '.join(signing['problems']))
    if not (signing['team'] and signing['bundle_id']):
        raise SigningError("Set the Apple team in the project's Apple signing settings first.")


def bundles(signing):
    """The app and each target as signing rows: name, bundle_id and what the bundle needs."""
    app = dict(name='', bundle_id=signing['bundle_id'], platform='ios', profile=signing['profile'],
               icloud_container=signing['icloud_container'], entitlements=signing['entitlements'],
               app_groups=signing['app_groups'], keychain_groups=signing['keychain_groups'])
    rows = [app]
    for target in signing['targets']:
        rows.append(dict(name=str(target.get('name', '')), bundle_id=str(target.get('bundle_id', '')),
                         platform=target.get('platform', 'ios'), profile=target.get('profile') or '',
                         icloud_container=target.get('icloud_container') or '',
                         entitlements=list(target.get('entitlements') or ()),
                         app_groups=list(target.get('app_groups') or ()),
                         keychain_groups=list(target.get('keychain_groups') or ())))
    return rows


def variable(prefix, name):
    return prefix + ('_' + re.sub(r'[^A-Z0-9]', '_', name.upper()) if name else '')


# ---- 1. xcodebuild ------------------------------------------------------------------------

def xcodebuild_arguments(signing, *, distribution=False):
    """Arguments for ``xcodebuild build`` or ``archive`` that sign the app and its targets.

    Development: automatic signing with the team, letting Xcode update profiles and register
    devices with the stored App Store Connect key. Distribution: manual "Apple Distribution"
    signing with each bundle's installed App Store profile, so an archive exports for TestFlight.
    """
    require_ready(signing)
    argv = []
    if distribution:
        profiles = signing['distribution']
        missing = [row['bundle_id'] for row in bundles(signing) if row['bundle_id'] not in profiles]
        if missing:
            raise SigningError('No installed App Store profile for ' + ', '.join(missing) + '. Download it in '
                               'Xcode or let an automatic export create it (export-options --automatic).')
        argv += ['CODE_SIGN_STYLE=Manual', 'CODE_SIGN_IDENTITY=' + CERTIFICATES['distribution']]
    else:
        argv += ['-allowProvisioningUpdates', '-allowProvisioningDeviceRegistration', *signing['authentication'],
                 'CODE_SIGN_STYLE=Automatic', 'CODE_SIGN_IDENTITY=' + CERTIFICATES['development']]
    argv.append('DEVELOPMENT_TEAM=' + signing['team'])
    for row in bundles(signing):
        argv.append(variable('BUILD_MANAGER_BUNDLE_ID', row['name']) + '=' + row['bundle_id'])
        if distribution:
            argv.append(variable('BUILD_MANAGER_PROFILE', row['name']) + '=' + signing['distribution'][row['bundle_id']])
    return argv


def export_options(signing, *, automatic=False, method='app-store-connect'):
    """ExportOptions for ``xcodebuild -exportArchive``.

    Manual (the default) names each bundle's installed App Store profile. ``automatic`` lets
    Xcode pick or create them; pass xcodebuild_arguments' ``-allowProvisioningUpdates`` and key
    arguments to the export as well.
    """
    require_ready(signing)
    options = dict(method=method, teamID=signing['team'], uploadSymbols=True, destination='export')
    if automatic:
        options['signingStyle'] = 'automatic'
        return options
    profiles = {row['bundle_id']: signing['distribution'].get(row['bundle_id']) for row in bundles(signing)}
    missing = [bundle for bundle, uuid in profiles.items() if not uuid]
    if missing:
        raise SigningError('No installed App Store profile for ' + ', '.join(missing) + '.')
    options.update(signingStyle='manual', signingCertificate=CERTIFICATES['distribution'],
                   provisioningProfiles=profiles)
    return options


# ---- profiles and identities ----------------------------------------------------------------

def decode(path, *, run=subprocess.run):
    """The plist inside a provisioning profile."""
    result = run(['/usr/bin/security', 'cms', '-D', '-i', str(path)], capture_output=True, check=False)
    if result.returncode:
        raise SigningError(f'{path} is not a readable provisioning profile.')
    return plistlib.loads(result.stdout)


def kind(profile):
    """development, ad-hoc, app-store or enterprise, as Apple issues them."""
    if profile.get('ProvisionsAllDevices'):
        return 'enterprise'
    if profile.get('Entitlements', {}).get('get-task-allow') is True:
        return 'development'
    return 'ad-hoc' if profile.get('ProvisionedDevices') else 'app-store'


def find_profile(uuid, *, home=None, run=subprocess.run):
    """(path, contents) of the installed profile with this UUID."""
    for directory in PROFILE_DIRECTORIES:
        folder = Path(home or Path.home()) / directory
        for path in sorted(folder.glob('*.mobileprovision')) if folder.is_dir() else ():
            if path.stem.lower() != uuid.lower():
                continue
            data = decode(path, run=run)
            if str(data.get('UUID', '')).lower() == uuid.lower():
                return path, data
    for directory in PROFILE_DIRECTORIES:  # profiles saved under another file name
        folder = Path(home or Path.home()) / directory
        for path in sorted(folder.glob('*.mobileprovision')) if folder.is_dir() else ():
            try:
                data = decode(path, run=run)
            except SigningError:
                continue
            if str(data.get('UUID', '')).lower() == uuid.lower():
                return path, data
    raise SigningError('The provisioning profile ' + uuid + ' is not installed on this Mac.')


def identities(*, run=subprocess.run):
    """[(sha1, name)] of the valid code-signing identities in the keychains."""
    result = run(['/usr/bin/security', 'find-identity', '-v', '-p', 'codesigning'],
                 capture_output=True, text=True, check=False)
    return IDENTITY.findall(result.stdout or '')


def identity(profile=None, *, purpose='development', run=subprocess.run):
    """(sha1, name) of the identity to sign with.

    With a profile: the keychain identity whose certificate the profile names. Without one,
    the only identity of that ``purpose`` (development, distribution or developer-id); several
    are ambiguous, so name the profile instead.
    """
    listing = identities(run=run)
    if profile is not None:
        allowed = {hashlib.sha1(bytes(certificate)).hexdigest().upper()
                   for certificate in profile.get('DeveloperCertificates', [])}
        for sha1, name in listing:
            if sha1 in allowed:
                return sha1, name
        raise SigningError("None of the profile's certificates is in this Mac's keychain with its private key.")
    prefixes = tuple(name + ':' for name in (CERTIFICATES[purpose], LEGACY_CERTIFICATES.get(purpose)) if name)
    found = sorted({(sha1, name) for sha1, name in listing if name.startswith(prefixes)})
    if len(found) != 1:
        raise SigningError(f'Found {len(found)} {CERTIFICATES[purpose]} identities in the keychain; '
                           'name the profile to choose one.' if found else
                           f'No {CERTIFICATES[purpose]} identity is in the keychain.')
    return found[0]


# ---- 2. re-signing --------------------------------------------------------------------------

def entitlements(profile, row, team, *, distribution=False, extra=None):
    """The entitlements ``row`` asks for, each checked against what ``profile`` grants."""
    granted = dict(profile.get('Entitlements', {}))
    prefix = (profile.get('ApplicationIdentifierPrefix') or [team])[0]
    application = granted.get('application-identifier', '')
    if application not in (f'{prefix}.{row["bundle_id"]}', f'{prefix}.*'):
        raise SigningError(f'The profile is for {application}, not {row["bundle_id"]}.')
    result = {'application-identifier': f'{prefix}.{row["bundle_id"]}', 'com.apple.developer.team-identifier': team,
              'get-task-allow': bool(granted.get('get-task-allow', False))}
    if distribution and granted.get('beta-reports-active'):
        result['beta-reports-active'] = True
    keychain = granted.get(KEYCHAIN_GROUPS, [])
    wanted = [f'{prefix}.{row["bundle_id"]}', *(f'{prefix}.{group}' for group in row['keychain_groups'])]
    if keychain:
        refused = [group for group in wanted if group not in keychain and f'{prefix}.*' not in keychain]
        if refused:
            raise SigningError('The profile does not grant the keychain groups ' + ', '.join(refused) + '.')
        result[KEYCHAIN_GROUPS] = wanted
    missing = [key for key in row['entitlements'] if granted.get(key) is not True]
    if missing:
        raise SigningError(f'The profile for {row["bundle_id"]} lacks ' + ', '.join(missing) + '.')
    result.update({key: True for key in row['entitlements']})
    groups = [group for group in row['app_groups'] if group not in granted.get(APP_GROUPS, [])]
    if groups:
        raise SigningError(f'The profile for {row["bundle_id"]} lacks the App Groups ' + ', '.join(groups) + '.')
    if row['app_groups']:
        result[APP_GROUPS] = list(row['app_groups'])
    container = row['icloud_container']
    if container:
        if container not in granted.get(CONTAINERS, []):
            raise SigningError(f'The profile for {row["bundle_id"]} lacks the iCloud container {container}.')
        result.update({CONTAINERS: [container], SERVICES: ['CloudKit'],
                       ENVIRONMENT: 'Production' if distribution else 'Development'})
        if container in granted.get(UBIQUITY, []):
            result[UBIQUITY] = [container]
    for key, value in (extra or {}).items():
        if key not in granted:
            raise SigningError(f'The profile for {row["bundle_id"]} does not grant {key}.')
        result[key] = value
    return result


@contextmanager
def opened(package, *, run=subprocess.run):
    """The .app inside ``package`` (a folder, ZIP or IPA), as a writable copy."""
    package = Path(package)
    with TemporaryDirectory(prefix='build-manager-signing-') as directory:
        if package.is_dir() and package.suffix == '.app':
            target = Path(directory) / package.name
            shutil.copytree(package, target, symlinks=True)
            yield target
            return
        run(['/usr/bin/ditto', '-x', '-k', '--norsrc', '--noextattr', '--noqtn', str(package), directory], check=True)
        apps = [path for path in (*Path(directory).glob('*.app'), *Path(directory).glob('Payload/*.app'))
                if path.is_dir()]
        if len(apps) != 1:
            raise SigningError('The package must contain exactly one app.')
        yield apps[0]


def nested_bundles(app):
    """App extensions and watch apps inside ``app``, deepest first."""
    found = {path for pattern in NESTED_BUNDLES for path in app.glob(pattern) if path.is_dir()}
    for bundle in list(found):
        found.update(nested_bundles(bundle))
    return sorted(found, key=lambda path: (-len(path.parts), str(path)))


def nested_code(bundle):
    """Frameworks and dylibs that belong to ``bundle`` itself, deepest first."""
    inner = set(nested_bundles(bundle))
    found = [path for pattern in NESTED_CODE for path in bundle.rglob(pattern)
             if not any(owner in path.parents for owner in inner)]
    return sorted(set(found), key=lambda path: (-len(path.parts), str(path)))


def bundle_id(bundle):
    return plistlib.loads((bundle / 'Info.plist').read_bytes()).get('CFBundleIdentifier', '')


def codesign(path, sha1, entitlements_file=None, *, run=subprocess.run):
    argv = ['/usr/bin/codesign', '--force', '--sign', sha1, '--timestamp=none', '--generate-entitlement-der']
    if entitlements_file:
        argv += ['--entitlements', str(entitlements_file)]
    run([*argv, str(path)], check=True)


def resign(package, output, signing, *, distribution=False, extra=None, devices=(), home=None, run=subprocess.run):
    """Sign a prebuilt app and its nested bundles with each bundle's profile; write ``output``."""
    require_ready(signing)
    rows = {row['bundle_id']: row for row in bundles(signing)}

    def profile_for(row):
        uuid = signing['distribution'].get(row['bundle_id']) if distribution else row['profile']
        if not uuid:
            raise SigningError(f'No {"App Store" if distribution else "development"} profile for {row["bundle_id"]}.')
        path, data = find_profile(uuid, home=home, run=run)
        expected = 'app-store' if distribution else 'development'
        if kind(data) != expected:
            raise SigningError(f'Profile {uuid} is a {kind(data)} profile, not {expected}.')
        if not distribution:
            covered = {udid.replace('-', '').casefold() for udid in data.get('ProvisionedDevices', [])}
            missing = [udid for udid in devices if udid.replace('-', '').casefold() not in covered]
            if missing:
                raise SigningError(f'The profile for {row["bundle_id"]} does not cover ' + ', '.join(missing) + '.')
        return path, data

    signed = []
    with opened(package, run=run) as app, TemporaryDirectory(prefix='build-manager-entitlements-') as scratch:
        if bundle_id(app) != signing['bundle_id']:
            raise SigningError(f'The app is {bundle_id(app)}, but the signing settings are for {signing["bundle_id"]}.')
        sha1 = name = None
        for bundle in [*nested_bundles(app), app]:
            identifier = bundle_id(bundle)
            row = rows.get(identifier)
            if row is None:
                raise SigningError(f'{bundle.relative_to(app.parent)} is {identifier}, which apple_signing does not '
                                   'declare. Add it to apple_signing.targets.')
            path, data = profile_for(row)
            bundle_sha1, bundle_name = identity(data, run=run)
            sha1, name = sha1 or bundle_sha1, name or bundle_name
            shutil.copy2(path, bundle / 'embedded.mobileprovision')
            for code in nested_code(bundle):
                codesign(code, bundle_sha1, run=run)
            plist = Path(scratch) / f'{len(signed)}.entitlements'
            plist.write_bytes(plistlib.dumps(entitlements(data, row, signing['team'], distribution=distribution,
                                                          extra=extra if bundle == app else None)))
            codesign(bundle, bundle_sha1, plist, run=run)
            signed.append(dict(bundle_id=identifier, profile=data.get('UUID', ''), identity=bundle_name))
        run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True)
        write(app, output, run=run)
    return dict(output=str(output), team=signing['team'], identity=name, bundles=signed)


def write(app, output, *, run=subprocess.run):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix == '.app':
        if output.exists():
            shutil.rmtree(output)
        shutil.copytree(app, output, symlinks=True)
        return
    if output.suffix == '.ipa':
        with TemporaryDirectory(prefix='build-manager-ipa-') as directory:
            payload = Path(directory) / 'Payload'
            payload.mkdir()
            shutil.copytree(app, payload / app.name, symlinks=True)
            output.unlink(missing_ok=True)
            run(['/usr/bin/ditto', '-c', '-k', '--norsrc', '--noextattr', '--noqtn', '--keepParent', str(payload),
                 str(output)], check=True)
        return
    from .packaging import zip_app
    zip_app(app, output, run=run)


# ---- 3. verification ------------------------------------------------------------------------

def signed_entitlements(bundle, *, run=subprocess.run):
    result = run(['/usr/bin/codesign', '-d', '--entitlements', ':-', str(bundle)], capture_output=True, check=False)
    text = result.stdout or b''
    start = text.find(b'<?xml')
    if result.returncode or start < 0:
        return {}
    return plistlib.loads(text[start:])


def verify(package, signing, *, distribution=False, devices=(), now=None, run=subprocess.run):
    """Check a signed app and every nested bundle against the Manager's signing values.

    Returns ``{bundles: [...], missing_targets: [...], problems: [...]}``; each bundle row names
    its bundle ID, profile UUID and kind, team and the problems found in it.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    rows = {row['bundle_id']: row for row in bundles(signing)}
    expected = 'app-store' if distribution else 'development'
    report = dict(bundles=[], missing_targets=[], problems=[])
    with opened(package, run=run) as app:
        result = run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], capture_output=True,
                     check=False)
        if result.returncode:
            report['problems'].append('The signature does not verify (codesign --verify --deep --strict).')
        found = set()
        for bundle in [app, *nested_bundles(app)]:
            identifier = bundle_id(bundle)
            found.add(identifier)
            problems, row = [], rows.get(identifier)
            facts = dict(path=str(bundle.relative_to(app.parent)), bundle_id=identifier, profile='', kind='', team='')
            if row is None:
                problems.append('apple_signing does not declare this bundle.')
            embedded = bundle / 'embedded.mobileprovision'
            if not embedded.is_file():
                problems.append('No embedded.mobileprovision.')
                data = {}
            else:
                data = decode(embedded, run=run)
                facts.update(profile=data.get('UUID', ''), kind=kind(data), team=(data.get('TeamIdentifier') or [''])[0])
                if facts['kind'] != expected:
                    problems.append(f'Signed with a {facts["kind"]} profile, not {expected}.')
                if signing['team'] and facts['team'] != signing['team']:
                    problems.append(f'The profile is for team {facts["team"]}, not {signing["team"]}.')
                application = data.get('Entitlements', {}).get('application-identifier', '')
                if application not in (f'{facts["team"]}.{identifier}', f'{facts["team"]}.*'):
                    problems.append(f'The profile is for {application}.')
                expires = data.get('ExpirationDate')
                if isinstance(expires, datetime.datetime):
                    expires = expires if expires.tzinfo else expires.replace(tzinfo=datetime.timezone.utc)
                    if expires <= now:
                        problems.append('The profile has expired.')
                if expected == 'development':
                    covered = {udid.replace('-', '').casefold() for udid in data.get('ProvisionedDevices', [])}
                    missing = [udid for udid in devices if udid.replace('-', '').casefold() not in covered]
                    if missing:
                        problems.append('The profile does not cover ' + ', '.join(missing) + '.')
            if row is not None:
                carried = signed_entitlements(bundle, run=run)
                if carried.get('application-identifier', '').split('.', 1)[-1] != identifier:
                    problems.append('The signed entitlements name another app ID.')
                lacking = [key for key in row['entitlements'] if carried.get(key) is not True]
                lacking += [group for group in row['app_groups'] if group not in carried.get(APP_GROUPS, [])]
                if row['icloud_container'] and row['icloud_container'] not in carried.get(CONTAINERS, []):
                    lacking.append(row['icloud_container'])
                if lacking:
                    problems.append('The signed app lacks ' + ', '.join(lacking) + '.')
            facts['problems'] = problems
            report['bundles'].append(facts)
            report['problems'] += [f'{identifier}: {problem}' for problem in problems]
        report['missing_targets'] = [row['bundle_id'] for row in bundles(signing)[1:]
                                     if row['platform'] == 'ios' and row['bundle_id'] not in found]
    return report


# ---- command line ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    arguments = commands.add_parser('xcodebuild-args', help='signing arguments for xcodebuild build or archive')
    arguments.add_argument('--distribution', action='store_true')
    export = commands.add_parser('export-options', help='write ExportOptions.plist for -exportArchive')
    export.add_argument('output', type=Path)
    export.add_argument('--automatic', action='store_true')
    export.add_argument('--method', default='app-store-connect')
    sign = commands.add_parser('resign', help='sign a prebuilt app and its nested bundles')
    sign.add_argument('package', type=Path)
    sign.add_argument('output', type=Path)
    sign.add_argument('--distribution', action='store_true')
    sign.add_argument('--entitlements', type=Path, help='extra entitlements the profile must grant')
    check = commands.add_parser('verify', help='check a signed app against the signing settings')
    check.add_argument('package', type=Path)
    check.add_argument('--distribution', action='store_true')
    pick = commands.add_parser('identity', help='the keychain identity to sign with')
    purpose = pick.add_mutually_exclusive_group()
    purpose.add_argument('--distribution', action='store_const', dest='purpose', const='distribution')
    purpose.add_argument('--developer-id', action='store_const', dest='purpose', const='developer-id')
    pick.add_argument('--profile', help='a profile UUID: its certificate decides')
    args = parser.parse_args(argv)
    signing = values()
    devices = json.loads(os.environ.get(DEVICES) or '[]')
    if args.command == 'xcodebuild-args':
        result = dict(argv=xcodebuild_arguments(signing, distribution=args.distribution))
    elif args.command == 'export-options':
        options = export_options(signing, automatic=args.automatic, method=args.method)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(plistlib.dumps(options))
        result = dict(output=str(args.output), options=options)
    elif args.command == 'resign':
        extra = plistlib.loads(args.entitlements.read_bytes()) if args.entitlements else None
        result = resign(args.package, args.output, signing, distribution=args.distribution, extra=extra,
                        devices=() if args.distribution else devices)
    elif args.command == 'verify':
        result = verify(args.package, signing, distribution=args.distribution, devices=devices)
    else:
        profile = find_profile(args.profile)[1] if args.profile else None
        sha1, name = identity(profile, purpose=args.purpose or 'development')
        result = dict(sha1=sha1, name=name)
    print(json.dumps(result, default=str))
    return 1 if result.get('problems') else 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
