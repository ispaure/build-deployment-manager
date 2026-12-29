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

    python -m build_manager.buildkit.signing xcodebuild-args [--distribution] [--platform tvos]
    python -m build_manager.buildkit.signing export-options OUTPUT.plist [--automatic] [--platform tvos]
    python -m build_manager.buildkit.signing resign PACKAGE OUTPUT [--distribution] [--entitlements FILE]
    python -m build_manager.buildkit.signing verify PACKAGE [--distribution] [--automatic] [--requirement] [--certificate SHA1]
                                                         [--cdhash PATH=HASH ...]
    python -m build_manager.buildkit.signing identity [--distribution | --developer-id] [--profile UUID]
    python -m build_manager.buildkit.signing check-profiles [--distribution] [--platform tvos]

verify --automatic and check-profiles need API 1.4; ``signed`` in the values needs 1.5. It is
False when the run chose an unsigned build, and signing for a device or the App Store then stops.

macOS apps distributed outside the App Store (API 1.3):

    python -m build_manager.buildkit.signing developer-id-status
    python -m build_manager.buildkit.signing developer-id-sign APP [OUTPUT.app] [--entitlements FILE]
    python -m build_manager.buildkit.signing developer-id-verify APP [--signed-only] [--cdhash PATH=HASH ...]
    python -m build_manager.buildkit.signing notarize PATH [--no-staple]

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

A tvOS app is its own build: its bundles are the declared tvOS ones, which may share the iOS
app's bundle ID. ``--platform tvos`` picks them for xcodebuild and export options; ``resign`` and
``verify`` read the platform from the built app.

``verify --requirement`` also checks each bundle and its frameworks and dylibs against the
requirement ``identifier "<id>" and anchor apple generic and certificate leaf[subject.OU] = <team>``
(plus ``certificate leaf = H"<SHA1>"`` with ``--certificate``), reads the designated requirement
and reports each one's CDHash; ``--cdhash`` compares them with recorded ones.

Developer ID signing uses the team's "Developer ID Application" identity, the hardened runtime
and a secure timestamp, inside out: loose Mach-O files and nested bundles first (a loose file
gets the stable identifier ``<app id>.<file name>``), then the app with ``--entitlements``.
``notarize`` submits through ``xcrun notarytool`` with the Manager's App Store Connect API key
(the same one xcodebuild receives), waits, and staples the ticket. ``developer-id-status`` names
what is missing on this Mac: the team, the certificate or the key.
"""
import argparse
from contextlib import contextmanager, nullcontext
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

def values(source=None, *, environment=None, directory=None):
    """The resolved signing values: a bridge request's ``apple_signing``, or ``apple.*`` settings.

    ``source`` may be either mapping; by default the settings come from BUILD_MANAGER_SETTINGS.
    Outside a Manager run, where that is not set, they come from the Manager's own settings
    (`manager_values`), so a tool run by hand sees the same team and key a run would.
    """
    if source is None:
        environment = os.environ if environment is None else environment
        source = (json.loads(environment.get(SETTINGS) or '{}') if SETTINGS in environment
                  else manager_values(directory))
    if not isinstance(source, dict):
        raise SigningError('Signing values must be a JSON object.')
    if any(key.startswith('apple.') for key in source):
        source = {key[len('apple.'):]: value for key, value in source.items() if key.startswith('apple.')}
    result = dict(signed=source.get('signed') is not False, team=source.get('team') or '', bundle_id=source.get('bundle_id') or '',
                  profile=source.get('profile') or '', icloud_container=source.get('icloud_container') or '',
                  entitlements=list(source.get('entitlements') or ()), app_groups=list(source.get('app_groups') or ()),
                  keychain_groups=list(source.get('keychain_groups') or ()),
                  platform=source.get('platform') or 'ios',
                  distribution_profile=source.get('distribution_profile') or '',
                  targets=[dict(row) for row in source.get('targets') or () if isinstance(row, dict)],
                  distribution=dict(source.get('distribution') or {}),
                  authentication=list(source.get('xcodebuild_authentication') or ()),
                  problems=[str(problem) for problem in source.get('problems') or ()])
    if source.get('source'):
        result['source'] = str(source['source'])
    return result


def manager_values(directory=None):
    """The signing values a run would receive, read from the Manager's settings for a tool run by hand.

    The project is the registered checkout that holds ``directory`` (by default the working
    folder): its own Apple signing values, resolved from installed profiles without asking
    Xcode to refresh them. Without one, the general team. Either way the team's stored App
    Store Connect key comes too. ``source`` says which.
    """
    from .. import apple_signing
    from ..registry import Registry, read_project_descriptor
    folder = Path(directory or os.getcwd()).resolve()
    try:
        registry = Registry()
        for row in registry.read()['projects'].values():
            root = Path(row['root']).resolve()
            if folder != root and root not in folder.parents:
                continue
            found = apple_signing.build_values(read_project_descriptor(root)[0],
                                               registry.path.parent / row['name'] / 'profile.json', refresh=False)
            if found:
                return dict(found, source='project ' + row['name'])
            break
        team = apple_signing.general().get('apple.team', '')
    except (OSError, ValueError, KeyError) as error:
        return dict(problems=['The Manager settings could not be read: ' + str(error)], source='none')
    return dict(team=team, xcodebuild_authentication=apple_signing.authentication_key(team) if team else [],
                problems=[], source='Manager general setting' if team else 'none')


def missing_store_profiles(bundle_ids):
    """The sentence for bundles without an installed App Store profile, naming both fixes."""
    return ('No installed App Store profile for ' + ', '.join(bundle_ids) + '. Either export with automatic '
            'signing, which creates it with the stored App Store Connect key '
            '(signing export-options OUTPUT.plist --automatic, with the xcodebuild-args key arguments on the '
            'export), or download it once in Xcode › Settings › Accounts › Download Manual Profiles, or from '
            'the Apple Developer site, and build again.')


def require_ready(signing):
    if signing.get('signed') is False:
        raise SigningError('This run builds unsigned (Signed is off). Check apple.signed before signing.')
    if signing['problems']:
        raise SigningError('Apple signing is not ready: ' + '; '.join(signing['problems']))
    if not (signing['team'] and signing['bundle_id']):
        raise SigningError("Set the Apple team in the project's Apple signing settings first.")


FAMILIES = dict(ios='ios', watchos='ios', tvos='tvos')
# CFBundleSupportedPlatforms of a built app, to the platform its signing rows use.
BUILT_PLATFORMS = {'iPhoneOS': 'ios', 'WatchOS': 'watchos', 'AppleTVOS': 'tvos', 'MacOSX': 'macos'}


def bundles(signing, platform=None):
    """The app and each target as signing rows: name, bundle_id, platform and what the bundle needs.

    With ``platform``, only the bundles built with it: an iOS app and its extensions and watch
    apps, or a tvOS app and its extensions. That build's own app comes first.
    """
    app = dict(name='', bundle_id=signing['bundle_id'], platform=signing.get('platform') or 'ios',
               profile=signing['profile'], icloud_container=signing['icloud_container'],
               entitlements=signing['entitlements'], app_groups=signing['app_groups'],
               keychain_groups=signing['keychain_groups'],
               distribution_profile=signing.get('distribution_profile') or '')
    rows = [app]
    for target in signing['targets']:
        rows.append(dict(name=str(target.get('name', '')), bundle_id=str(target.get('bundle_id', '')),
                         platform=target.get('platform', 'ios'), profile=target.get('profile') or '',
                         icloud_container=target.get('icloud_container') or '',
                         entitlements=list(target.get('entitlements') or ()),
                         app_groups=list(target.get('app_groups') or ()),
                         keychain_groups=list(target.get('keychain_groups') or ()),
                         distribution_profile=target.get('distribution_profile') or ''))
    for row in rows:  # values from before API 1.3 carry App Store profiles only by bundle ID
        if not row['distribution_profile'] and FAMILIES.get(row['platform']) == FAMILIES.get(app['platform']):
            row['distribution_profile'] = signing.get('distribution', {}).get(row['bundle_id'], '')
    if platform is None:
        return rows
    family = FAMILIES.get(platform)
    if family is None:
        raise SigningError(f'{platform} apps are not signed with iOS profiles; use the Developer ID commands.')
    rows = [row for row in rows if FAMILIES.get(row['platform']) == family]
    if not rows:
        raise SigningError(f'apple_signing declares no {platform} bundle.')
    rows.sort(key=lambda row: (row['bundle_id'] != signing['bundle_id'], row['platform'] == 'watchos'))
    return rows


def built_platform(app):
    """ios, watchos, tvos or macos: what a built .app was built for."""
    info = plistlib.loads((Path(app) / 'Info.plist').read_bytes()) if (Path(app) / 'Info.plist').is_file() else {}
    if not info and (Path(app) / 'Contents/Info.plist').is_file():
        return 'macos'
    for name in info.get('CFBundleSupportedPlatforms', []):
        if name in BUILT_PLATFORMS:
            return BUILT_PLATFORMS[name]
    return 'ios'



def variable(prefix, name):
    return prefix + ('_' + re.sub(r'[^A-Z0-9]', '_', name.upper()) if name else '')


# ---- 1. xcodebuild ------------------------------------------------------------------------

def xcodebuild_arguments(signing, *, distribution=False, platform=None):
    """Arguments for ``xcodebuild build`` or ``archive`` that sign the app and its targets.

    Development: automatic signing with the team, letting Xcode update profiles and register
    devices with the stored App Store Connect key. Distribution: manual "Apple Distribution"
    signing with each bundle's installed App Store profile, so an archive exports for TestFlight.
    """
    require_ready(signing)
    rows = bundles(signing, platform or signing.get('platform') or 'ios')
    argv = []
    if distribution:
        missing = [row['bundle_id'] for row in rows if not row['distribution_profile']]
        if missing:
            raise SigningError(missing_store_profiles(missing))
        argv += ['CODE_SIGN_STYLE=Manual', 'CODE_SIGN_IDENTITY=' + CERTIFICATES['distribution']]
    else:
        argv += ['-allowProvisioningUpdates', '-allowProvisioningDeviceRegistration', *signing['authentication'],
                 'CODE_SIGN_STYLE=Automatic', 'CODE_SIGN_IDENTITY=' + CERTIFICATES['development']]
    argv.append('DEVELOPMENT_TEAM=' + signing['team'])
    # The build's own app also answers to the unsuffixed names, also when it is a target (a tvOS app).
    named = [('', rows[0])] if rows[0]['name'] else []
    for name, row in [*named, *((row['name'], row) for row in rows)]:
        argv.append(variable('BUILD_MANAGER_BUNDLE_ID', name) + '=' + row['bundle_id'])
        if distribution:
            argv.append(variable('BUILD_MANAGER_PROFILE', name) + '=' + row['distribution_profile'])
    return argv


def export_options(signing, *, automatic=False, method='app-store-connect', platform=None):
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
    profiles = {row['bundle_id']: row['distribution_profile']
                for row in bundles(signing, platform or signing.get('platform') or 'ios')}
    missing = [bundle for bundle, uuid in profiles.items() if not uuid]
    if missing:
        raise SigningError(missing_store_profiles(missing))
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


def _der(data, start):
    """(tag, content start, content end) of the DER element at ``start``."""
    tag, length, at = data[start], data[start + 1], start + 2
    if length & 0x80:
        count = length & 0x7F
        length, at = int.from_bytes(data[at:at + count], 'big'), at + count
    return tag, at, at + length


def _children(data, start, end):
    while start < end:
        tag, inner, after = _der(data, start)
        yield tag, inner, after
        start = after


def certificate_facts(der):
    """{'team': subject OU, 'issued': notBefore} of a DER certificate; {} when it cannot be read."""
    try:
        _, inner, end = _der(der, 0)
        _, tbs, tbs_end = _der(der, inner)
        fields = [field for field in _children(der, tbs, tbs_end) if field[0] != 0xA0]  # skip [0] version
        _, validity, validity_end = fields[3]
        tag, first, first_end = next(_children(der, validity, validity_end))
        text = der[first:first_end].decode()
        issued = datetime.datetime.strptime(('20' + text if tag == 0x17 else text)[:14], '%Y%m%d%H%M%S')
        team = ''
        _, subject, subject_end = fields[4]
        for _, rdn, rdn_end in _children(der, subject, subject_end):
            for _, pair, pair_end in _children(der, rdn, rdn_end):
                (_, oid, oid_end), (_, value, value_end) = list(_children(der, pair, pair_end))[:2]
                if der[oid:oid_end] == bytes([0x55, 0x04, 0x0B]):  # 2.5.4.11, organizational unit
                    team = der[value:value_end].decode(errors='replace')
        return dict(team=team, issued=issued.replace(tzinfo=datetime.timezone.utc))
    except (IndexError, ValueError, StopIteration, UnicodeDecodeError):
        return {}


def keychain_certificates(*, run=subprocess.run):
    """{sha1: certificate_facts} for the certificates in the keychain search list."""
    import base64
    result = run(['/usr/bin/security', 'find-certificate', '-a', '-Z', '-p'], capture_output=True, text=True,
                 check=False)
    found = {}
    for sha1, body in re.findall(r'SHA-1 hash: ([0-9A-F]{40})\s+-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----',
                                 result.stdout or '', re.S):
        try:
            found[sha1] = certificate_facts(base64.b64decode(''.join(body.split())))
        except ValueError:
            continue
    return found


def identity(profile=None, *, purpose='development', team='', run=subprocess.run):
    """(sha1, name) of the identity to sign with: always one, and always the same one.

    The keychain identities of that ``purpose`` (development, distribution or developer-id),
    of ``team`` when given (the certificate's own team, its subject OU: an Apple Development
    certificate's name carries the person's ID, not the team's). With a profile, only those
    whose certificate it names. Of those, the most recently issued, as Xcode's automatic
    signing picks, so every build signs with one certificate and its installs share one expiry.
    """
    listing = identities(run=run)
    facts = keychain_certificates(run=run)
    if profile is not None:
        allowed = {hashlib.sha1(bytes(certificate)).hexdigest().upper()
                   for certificate in profile.get('DeveloperCertificates', [])}
        found = [(sha1, name) for sha1, name in listing if sha1 in allowed]
        if not found:
            raise SigningError("None of the profile's certificates is in this Mac's keychain with its private key.")
    else:
        prefixes = tuple(name + ':' for name in (CERTIFICATES[purpose], LEGACY_CERTIFICATES.get(purpose)) if name)
        found = [(sha1, name) for sha1, name in listing if name.startswith(prefixes)]
    if team:
        found = [(sha1, name) for sha1, name in found if facts.get(sha1, {}).get('team') == team
                 or (not facts.get(sha1, {}).get('team') and name.endswith(f'({team})'))]
    if not found:
        raise SigningError(f'No {CERTIFICATES[purpose]} identity' + (f' for team {team}' if team else '') +
                           ' is in the keychain.')
    oldest = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    return max(sorted(set(found)), key=lambda item: facts.get(item[0], {}).get('issued') or oldest)


def newest_identity_gap(profile, *, purpose, team, run=subprocess.run):
    """A sentence when ``profile`` does not list the identity the Manager signs with, else ''."""
    try:
        sha1, name = identity(purpose=purpose, team=team, run=run)
    except SigningError:
        return ''
    listed = {hashlib.sha1(bytes(certificate)).hexdigest().upper()
              for certificate in profile.get('DeveloperCertificates', [])}
    if sha1 in listed:
        return ''
    fix = ('Build once with the xcodebuild-args arguments, which have Xcode regenerate its team profiles '
           'with every current certificate, or let the Manager refresh it before a run'
           if profile.get('IsXcodeManaged') else
           'Edit the profile on the Apple Developer site to include it, then download it again')
    return f'It does not list {name} ({sha1[:8]}), the newest certificate, which builds sign with. {fix}.'


# ---- 2. re-signing --------------------------------------------------------------------------

def profile_gaps(granted, row, team):
    """What a profile's ``granted`` entitlements lack of ``row``'s declared capabilities, App Groups,
    iCloud container and (only when declared) keychain groups."""
    lacking = [key for key in row['entitlements'] if granted.get(key) is not True]
    lacking += [group for group in row['app_groups'] if group not in granted.get(APP_GROUPS, [])]
    container = row['icloud_container']
    if container and container not in granted.get(CONTAINERS, []):
        lacking.append(container)
    keychain = granted.get(KEYCHAIN_GROUPS, [])
    if row['keychain_groups'] and f'{team}.*' not in keychain:
        lacking += [f'{team}.{group}' for group in row['keychain_groups'] if f'{team}.{group}' not in keychain]
    return lacking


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
    if row['keychain_groups']:  # only when declared: a wildcard profile grants them to every app
        keychain = granted.get(KEYCHAIN_GROUPS, [])
        wanted = [f'{prefix}.{row["bundle_id"]}', *(f'{prefix}.{group}' for group in row['keychain_groups'])]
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


def is_app(path):
    return Path(path).is_dir() and Path(path).suffix == '.app'


def clone(source, target):
    """Copy a folder as an APFS clone where the volume allows (no data is copied), else plainly.

    Returns 'clone' or 'copy'. ``target`` must not exist yet.
    """
    source, target = Path(source), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == 'darwin':
        cloned = subprocess.run(['/bin/cp', '-cR', str(source), str(target)], capture_output=True, check=False)
        if not cloned.returncode:
            return 'clone'
        if target.exists():
            shutil.rmtree(target)
    shutil.copytree(source, target, symlinks=True)
    return 'copy'


@contextmanager
def opened(package, *, writable=False, beside=None, run=subprocess.run):
    """The .app inside ``package`` (a folder, ZIP or IPA).

    An .app folder is read where it is; ``writable`` gives a clone of it instead. A ZIP or IPA
    is unpacked into a temporary folder, beside ``beside`` when given so a later move or clone
    stays on that volume.
    """
    package = Path(package)
    if is_app(package) and not writable:
        yield package
        return
    if beside:
        Path(beside).mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.build-manager-signing-', dir=beside) as directory:
        if is_app(package):
            target = Path(directory) / package.name
            clone(package, target)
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
    """Sign a prebuilt app and its nested bundles with each bundle's profile; write ``output``.

    An .app is signed where it is when ``output`` is None or the same path, and an .app
    ``output`` from an .app starts as an APFS clone, so a large bundle is never copied. A ZIP
    or IPA output is packed from a clone beside it.
    """
    require_ready(signing)
    package = Path(package)
    output = Path(output) if output else package
    if output == package and not is_app(package):
        raise SigningError('Only an .app folder can be signed in place; name an output for a ZIP or IPA.')
    direct = is_app(package) and output.suffix == '.app'
    if direct and output != package:
        if output.exists():
            shutil.rmtree(output)
        clone(package, output)

    def profile_for(row):
        uuid = row['distribution_profile'] if distribution else row['profile']
        if not uuid:
            raise SigningError(missing_store_profiles([row['bundle_id']]) if distribution
                               else f'No development profile for {row["bundle_id"]}.')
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
    working = nullcontext(output) if direct else opened(package, writable=True, beside=output.parent, run=run)
    with working as app, TemporaryDirectory(prefix='build-manager-entitlements-') as scratch:
        declared = bundles(signing, built_platform(app))
        rows = {row['bundle_id']: row for row in declared}
        if bundle_id(app) != declared[0]['bundle_id']:
            raise SigningError(f'The app is {bundle_id(app)}, but the signing settings are for '
                               f'{declared[0]["bundle_id"]}.')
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
            signed.append(dict(bundle_id=identifier, profile=data.get('UUID', ''), identity=bundle_name,
                               identity_sha1=bundle_sha1))
        run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True)
        if not direct:
            write(app, output, run=run)
    return dict(output=str(output), team=signing['team'], identity=name, identity_sha1=sha1, bundles=signed)


ZIP = '/usr/bin/zip'


def write(app, output, *, run=subprocess.run):
    """Write a signed ``app`` (a working copy that may be moved) as ``output``: .app, .ipa or .zip."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix == '.app':
        if output.exists():
            shutil.rmtree(output)
        shutil.move(str(app), str(output))  # a rename beside the output; a copy only across volumes
        return
    if output.suffix == '.ipa':
        # The app's Info.plist is the archive's first entry, which App Store tooling reads first.
        # zip stores symlinks as links (-y) and no extended attributes or AppleDouble files (-X);
        # the second pass adds the rest and keeps the entry already there in its place.
        output = output.absolute()
        with TemporaryDirectory(prefix='.build-manager-ipa-', dir=output.parent) as directory:
            payload = Path(directory) / 'Payload'
            payload.mkdir()
            clone(app, payload / app.name)
            output.unlink(missing_ok=True)
            run([ZIP, '-q', '-X', '-y', str(output), f'Payload/{app.name}/Info.plist'], cwd=directory, check=True)
            run([ZIP, '-q', '-X', '-y', '-r', str(output), 'Payload'], cwd=directory, check=True)
        return
    from .packaging import zip_app
    zip_app(app, output, run=run)


# ---- 3. verification ------------------------------------------------------------------------

def check_profiles(signing, *, distribution=False, devices=(), platform=None, home=None, now=None,
                   run=subprocess.run):
    """Check the profiles a build would use, before there is a package: for planning.

    For each bundle of ``platform`` (the app's by default): the profile is installed, of the
    right kind, unexpired, for the team and app ID, covers ``devices`` (development), and its
    certificate is in the keychain, and it grants the bundle's declared capabilities, App Groups
    and iCloud container. Returns ``{bundles: [...], problems: [...]}``; a bundle whose profile is
    not resolved or not installed has ``installed`` false.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    expected = 'app-store' if distribution else 'development'
    report = dict(bundles=[], problems=[])
    for row in bundles(signing, platform or signing.get('platform') or 'ios'):
        uuid = row['distribution_profile'] if distribution else row['profile']
        facts = dict(name=row['name'], bundle_id=row['bundle_id'], platform=row['platform'], profile=uuid, kind='',
                     expires='', covered=[], missing=[], identity_sha1='', installed=False, problems=[])
        try:
            if not uuid:
                raise SigningError(missing_store_profiles([row['bundle_id']]) if distribution
                                   else 'No development profile is resolved.')
            _, data = find_profile(uuid, home=home, run=run)
        except SigningError as error:
            facts['problems'].append(str(error))
            data = None
        if data is not None:
            facts['kind'] = kind(data)
            if facts['kind'] != expected:
                facts['problems'].append(f'It is a {facts["kind"]} profile, not {expected}.')
            team = (data.get('TeamIdentifier') or [''])[0]
            if signing['team'] and team != signing['team']:
                facts['problems'].append(f'It is for team {team}, not {signing["team"]}.')
            application = data.get('Entitlements', {}).get('application-identifier', '')
            if application not in (f'{team}.{row["bundle_id"]}', f'{team}.*'):
                facts['problems'].append(f'It is for {application}.')
            facts['installed'] = True
            lacking = profile_gaps(data.get('Entitlements', {}), row, team)
            if lacking:
                facts['problems'].append('It lacks ' + ', '.join(lacking) + '.')
            expires = data.get('ExpirationDate')
            if isinstance(expires, datetime.datetime):
                expires = expires if expires.tzinfo else expires.replace(tzinfo=datetime.timezone.utc)
                facts['expires'] = expires.isoformat()
                if expires <= now:
                    facts['problems'].append('It has expired.')
            if not distribution:
                listed = {udid.replace('-', '').casefold() for udid in data.get('ProvisionedDevices', [])}
                for udid in devices:
                    covered = data.get('ProvisionsAllDevices') or udid.replace('-', '').casefold() in listed
                    facts['covered' if covered else 'missing'].append(udid)
                if facts['missing']:
                    facts['problems'].append('It does not cover ' + ', '.join(facts['missing']) + '.')
            try:
                facts['identity_sha1'] = identity(data, run=run)[0]
            except SigningError as error:
                facts['problems'].append(str(error))
            gap = newest_identity_gap(data, purpose='distribution' if distribution else 'development', team=team,
                                      run=run)
            if gap:
                facts['problems'].append(gap)
        report['bundles'].append(facts)
        report['problems'] += [f'{row["bundle_id"]}: {problem}' for problem in facts['problems']]
    return report


def signed_entitlements(bundle, *, run=subprocess.run):
    result = run(['/usr/bin/codesign', '-d', '--entitlements', ':-', str(bundle)], capture_output=True, check=False)
    text = result.stdout or b''
    start = text.find(b'<?xml')
    if result.returncode or start < 0:
        return {}
    return plistlib.loads(text[start:])


def verify(package, signing, *, distribution=False, automatic=False, devices=(), now=None, requirement=False,
           certificate=None, cdhashes=None, run=subprocess.run):
    """Check a signed app and every nested bundle against the Manager's signing values.

    Returns ``{bundles: [...], missing_targets: [...], problems: [...]}``; each bundle row names
    its bundle ID, the embedded profile's UUID (``profile``) and kind, team, the profile the
    Manager resolved before the build (``resolved``) and the problems found in it.

    Each embedded profile must be the one the Manager resolved, unless ``automatic``: Xcode signed
    the build itself (``xcodebuild-args`` or ``export-options --automatic``) and may have made or
    refreshed a profile mid-build. Then any profile passes that every other check passes: right
    kind, team and app ID, unexpired, covering ``devices``, granting every declared capability and
    naming the signing certificate; ``profile_changed`` marks one the Manager had not resolved.
    An Xcode-managed development profile is treated the same way without ``automatic``: only
    Xcode embeds one other than the profile it was given, as when a new certificate makes it
    regenerate its team profiles.
    With ``requirement``
    (or ``certificate`` or ``cdhashes``) the report also has ``code``: each bundle, framework and
    dylib with its identifier, designated requirement and CDHash, checked as `requirements` does.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    expected = 'app-store' if distribution else 'development'
    report = dict(bundles=[], missing_targets=[], problems=[])
    with opened(package, run=run) as app:
        declared = bundles(signing, built_platform(app))
        rows = {row['bundle_id']: row for row in declared}
        result = run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], capture_output=True,
                     check=False)
        if result.returncode:
            report['problems'].append('The signature does not verify (codesign --verify --deep --strict).')
        found = set()
        for bundle in [app, *nested_bundles(app)]:
            identifier = bundle_id(bundle)
            found.add(identifier)
            problems, row = [], rows.get(identifier)
            facts = dict(path=str(bundle.relative_to(app.parent)), bundle_id=identifier, profile='', kind='', team='',
                         resolved='', profile_changed=False)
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
                chosen = (row and (row['distribution_profile'] if distribution else row['profile'])) or ''
                facts['resolved'] = chosen
                if chosen and facts['profile'].lower() != chosen.lower():
                    # Only Xcode embeds an Xcode-managed development profile other than the one it was
                    # given (resign embeds exactly that one), so such a profile is Xcode's own choice.
                    if automatic or (not distribution and data.get('IsXcodeManaged')):
                        facts['profile_changed'] = True
                    else:
                        problems.append(f'It embeds profile {facts["profile"]}, not the Manager\'s {chosen}.')
                named = [hashlib.sha1(bytes(certificate)).hexdigest().upper()
                         for certificate in data.get('DeveloperCertificates', [])]
                if not named:
                    problems.append('The embedded profile names no certificate.')
                elif run(['/usr/bin/codesign', '--verify', '--strict',
                          '-R=' + ' or '.join(f'certificate leaf = H"{sha1}"' for sha1 in named), str(bundle)],
                         capture_output=True, check=False).returncode:
                    problems.append('It is not signed with a certificate its embedded profile names.')
                if signing['team'] and facts['team'] != signing['team']:
                    problems.append(f'The profile is for team {facts["team"]}, not {signing["team"]}.')
                application = data.get('Entitlements', {}).get('application-identifier', '')
                if application not in (f'{facts["team"]}.{identifier}', f'{facts["team"]}.*'):
                    problems.append(f'The profile is for {application}.')
                gaps = profile_gaps(data.get('Entitlements', {}), row, facts['team']) if row is not None else []
                if gaps:
                    problems.append('The embedded profile lacks ' + ', '.join(gaps) + '.')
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
        report['missing_targets'] = [row['bundle_id'] for row in declared[1:]
                                     if row['platform'] != 'watchos' and row['bundle_id'] not in found]
        if requirement or certificate or cdhashes:
            items = [(code, None) for bundle in [app, *nested_bundles(app)] for code in nested_code(bundle)]
            items += [(bundle, bundle_id(bundle)) for bundle in [app, *nested_bundles(app)]]
            checked = requirements(app, items, signing['team'], certificate=certificate, cdhashes=cdhashes, run=run)
            report['code'] = checked['code']
            report['problems'] += checked['problems']
    return report


# ---- 4. designated requirement and CDHash ---------------------------------------------------

def signature_details(path, *, run=subprocess.run):
    """codesign's description of a signature: Identifier, TeamIdentifier, CDHash, Authority, flags, Timestamp."""
    result = run(['/usr/bin/codesign', '-dvvv', str(path)], capture_output=True, text=True, check=False)
    text = (result.stderr or '') + (result.stdout or '')
    details = dict(signed=not result.returncode, authority=re.findall(r'^Authority=(.+)$', text, re.M))
    for name in ('Identifier', 'TeamIdentifier', 'CDHash', 'Timestamp'):
        found = re.search(rf'^{name}=(.+)$', text, re.M)
        details[name.lower()] = found.group(1).strip() if found else ''
    flags = re.search(r'flags=0x[0-9a-f]+\(([^)]*)\)', text)
    details['flags'] = flags.group(1).split(',') if flags else []
    return details


def designated(path, *, run=subprocess.run):
    """The designated requirement a signature carries, as codesign prints it."""
    result = run(['/usr/bin/codesign', '-d', '-r-', str(path)], capture_output=True, text=True, check=False)
    found = re.search(r'designated => (.+)$', (result.stdout or '') + (result.stderr or ''), re.M)
    return found.group(1).strip() if found else ''


def requirement_for(identifier, team, certificate=None):
    """The requirement a bundle signed for this team must meet."""
    text = f'identifier "{identifier}" and anchor apple generic and certificate leaf[subject.OU] = "{team}"'
    return text + (f' and certificate leaf = H"{certificate.upper()}"' if certificate else '')


def requirements(app, items, team, *, certificate=None, cdhashes=None, run=subprocess.run):
    """Check each signed ``(path, identifier)`` against its requirement; report identifiers and CDHashes.

    The check is ``codesign --verify -R`` with `requirement_for`, never the wording of the designated
    requirement, which is reported as found. An identifier of None takes the one the signature carries (a framework or dylib). ``cdhashes``
    maps a path from the app's folder (``Game.app/Frameworks/Lib.framework``) or an identifier to
    the CDHash recorded for it.
    """
    report = dict(code=[], problems=[])
    if not team:
        report['problems'].append('No Apple team is set, so no requirement can be checked.')
        return report
    recorded = dict(cdhashes or {})
    for path, identifier in items:
        details = signature_details(path, run=run)
        identifier = identifier or details['identifier']
        relative = str(Path(path).relative_to(Path(app).parent))
        row = dict(path=relative, identifier=identifier, cdhash=details['cdhash'],
                   designated=designated(path, run=run), problems=[])
        if not details['signed']:
            row['problems'].append('It is not signed.')
        else:
            if details['teamidentifier'] != team:
                row['problems'].append(f'It is signed by team {details["teamidentifier"] or "none"}, not {team}.')
            # codesign judges the requirement: the designated one's wording differs by certificate
            # (Apple Development names the leaf's CN, Developer ID its OU) and is only reported.
            wanted = requirement_for(identifier, team, certificate)
            if run(['/usr/bin/codesign', '--verify', '--strict', '-R=' + wanted, str(path)],
                   capture_output=True, check=False).returncode:
                row['problems'].append('It does not satisfy ' + wanted + '.')
        expected = recorded.get(relative) or recorded.get(identifier)
        if expected and expected.lower() != row['cdhash'].lower():
            row['problems'].append(f'Its CDHash is {row["cdhash"] or "missing"}, not the recorded {expected}.')
        report['code'].append(row)
        report['problems'] += [f'{relative}: {problem}' for problem in row['problems']]
    return report


# ---- 5. macOS Developer ID ------------------------------------------------------------------

MACHO = {b'\xfe\xed\xfa\xce', b'\xfe\xed\xfa\xcf', b'\xce\xfa\xed\xfe', b'\xcf\xfa\xed\xfe',
         b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca'}
MAC_BUNDLES = ('.app', '.framework', '.appex', '.xpc', '.bundle', '.plugin')
NOTARY_TIMEOUT = '2h'


def is_macho(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.suffix == '.class':
        return False
    with path.open('rb') as handle:
        return handle.read(4) in MACHO


def _main_executable(bundle):
    """The executable a bundle's own signature covers, or None."""
    for info in (bundle / 'Contents/Info.plist', bundle / 'Resources/Info.plist', bundle / 'Info.plist'):
        if info.is_file():
            name = plistlib.loads(info.read_bytes()).get('CFBundleExecutable')
            break
    else:
        name = None
    name = name or bundle.stem
    for candidate in (bundle / 'Contents/MacOS' / name, bundle / name, bundle / 'Versions/Current' / name):
        if candidate.exists():
            return candidate.resolve()
    return None


def mac_code(app):
    """[(path, kind)] of the code inside a macOS app, deepest first; kind is bundle or file.

    Bundles are nested apps, frameworks, extensions, XPC services and plug-ins; files are Mach-O
    executables and libraries that no bundle's own signature covers.
    """
    app = Path(app)
    bundles = sorted({path for suffix in MAC_BUNDLES for path in (app / 'Contents').rglob('*' + suffix)
                      if path.is_dir() and not path.is_symlink() and '/Versions/Current/' not in path.as_posix()})
    covered = {main for main in (_main_executable(bundle) for bundle in [app, *bundles]) if main}
    files = [path for path in (app / 'Contents').rglob('*')
             if '/Versions/Current/' not in path.as_posix() and is_macho(path) and path.resolve() not in covered]
    items = [(path, 'bundle') for path in bundles] + [(path, 'file') for path in files]
    return sorted(items, key=lambda item: (-len(item[0].parts), item[1] == 'bundle', str(item[0])))


def notary_key(signing):
    """(key path, key ID, issuer ID) of the Manager's App Store Connect API key, or None."""
    arguments = list(signing.get('authentication') or ())
    found = dict(zip(arguments[::2], arguments[1::2]))
    key = found.get('-authenticationKeyPath')
    if not (key and found.get('-authenticationKeyID') and found.get('-authenticationKeyIssuerID')):
        return None
    return key, found['-authenticationKeyID'], found['-authenticationKeyIssuerID']


def developer_id_status(signing, *, run=subprocess.run):
    """What signing and notarizing a macOS app needs on this Mac: ``{identity, key, problems}``."""
    team, problems, chosen = signing['team'], [], None
    if not team:
        problems.append("Set the Apple team in the project's Apple signing settings or in Manager settings › "
                        'Apple signing.')
    else:
        try:
            chosen = identity(purpose='developer-id', team=team, run=run)
        except SigningError:
            problems.append(f'No "Developer ID Application" certificate for team {team} is in this Mac\'s keychain. '
                            'The team\'s Account Holder creates it in Xcode › Settings › Accounts › Manage '
                            'Certificates › + › Developer ID Application, or on the Apple Developer site, and '
                            'installs it with its private key on this Mac.')
    key = notary_key(signing)
    if not key:
        problems.append('No App Store Connect API key is stored for the team, so nothing can be notarized. Add one '
                        'to the TestFlight account in Manager settings › Accounts (a team key with the Developer '
                        'role or higher).')
    return dict(team=team, identity=dict(sha1=chosen[0], name=chosen[1]) if chosen else None,
                key=dict(path=key[0], id=key[1], issuer=key[2]) if key else None, problems=problems)


def developer_id_sign(app, signing, *, output=None, entitlements_file=None, run=subprocess.run):
    """Sign a macOS app for Developer ID distribution: hardened runtime, timestamp, inside out.

    Signs ``app`` in place, or a copy at ``output`` (an .app path). Returns what was signed.
    """
    app = Path(app)
    if not (app.suffix == '.app' and (app / 'Contents/Info.plist').is_file()):
        raise SigningError(f'{app} is not a macOS app.')
    status = developer_id_status(signing, run=run)
    if not status['identity']:
        raise SigningError(' '.join(problem for problem in status['problems'] if 'API key' not in problem))
    if entitlements_file:
        rights = plistlib.loads(Path(entitlements_file).read_bytes())
        if rights.get('get-task-allow'):
            raise SigningError('Developer ID apps cannot carry get-task-allow; notarization refuses them.')
    if output and Path(output) != app:
        output = Path(output)
        if output.exists():
            shutil.rmtree(output)
        clone(app, output)
        app = output
    sha1 = status['identity']['sha1']
    app_id = plistlib.loads((app / 'Contents/Info.plist').read_bytes()).get('CFBundleIdentifier', '')
    base = ['/usr/bin/codesign', '--force', '--options', 'runtime', '--timestamp', '--sign', sha1]
    signed = []
    for path, kind_ in mac_code(app):
        argv = list(base)
        if kind_ == 'file':
            argv += ['--identifier', app_id + '.' + re.sub(r'[^A-Za-z0-9-]+', '-', path.name).strip('-')]
        run([*argv, str(path)], check=True)
        signed.append(str(path.relative_to(app.parent)))
    run([*base, *(['--entitlements', str(entitlements_file)] if entitlements_file else []), str(app)], check=True)
    signed.append(app.name)
    run(['/usr/bin/codesign', '--verify', '--strict', '--deep', str(app)], check=True)
    return dict(app=str(app), identity=status['identity']['name'], team=signing['team'], signed=signed)


def developer_id_verify(app, signing, *, notarized=True, cdhashes=None, run=subprocess.run):
    """Check a Developer ID app: the signature, each piece's runtime and timestamp, and Gatekeeper.

    ``notarized`` (the default) also requires ``spctl`` to accept it and its ticket to be stapled.
    """
    app = Path(app)
    report = dict(problems=[], code=[])
    if run(['/usr/bin/codesign', '--verify', '--strict', '--deep', '--verbose=2', str(app)],
           capture_output=True, check=False).returncode:
        report['problems'].append('The signature does not verify (codesign --verify --strict --deep).')
    app_id = plistlib.loads((app / 'Contents/Info.plist').read_bytes()).get('CFBundleIdentifier', '')
    items = [(path, None) for path, _ in mac_code(app)] + [(app, app_id)]
    checked = requirements(app, items, signing['team'], cdhashes=cdhashes, run=run)
    report['code'], report['problems'] = checked['code'], report['problems'] + checked['problems']
    for path, _ in items:
        details = signature_details(path, run=run)
        relative = str(Path(path).relative_to(app.parent))
        if details['signed'] and not any(name.startswith(CERTIFICATES['developer-id'] + ':')
                                         for name in details['authority']):
            report['problems'].append(f'{relative}: It is not signed with a Developer ID Application certificate.')
        if details['signed'] and 'runtime' not in details['flags']:
            report['problems'].append(f'{relative}: It lacks the hardened runtime.')
        if details['signed'] and not details['timestamp']:
            report['problems'].append(f'{relative}: It has no secure timestamp.')
    if notarized:
        assessed = run(['/usr/sbin/spctl', '--assess', '--type', 'execute', '-vv', str(app)],
                       capture_output=True, text=True, check=False)
        report['gatekeeper'] = ((assessed.stderr or '') + (assessed.stdout or '')).strip()
        if assessed.returncode:
            report['problems'].append('Gatekeeper rejects it (spctl --assess): ' + report['gatekeeper'])
        if run(['/usr/bin/xcrun', 'stapler', 'validate', str(app)], capture_output=True, check=False).returncode:
            report['problems'].append('No notarization ticket is stapled to it (stapler validate).')
    return report


def notarize(path, signing, *, staple=True, run=subprocess.run):
    """Submit an .app, ZIP, disk image or installer to Apple's notary service, wait, and staple it.

    Uses the Manager's App Store Connect API key. A ZIP is submitted as it is, and the app inside
    it is stapled and zipped again. Returns ``{id, status, stapled}``; a rejection raises with
    the notary log's issues.
    """
    path = Path(path)
    key = notary_key(signing)
    if not key:
        raise SigningError(' '.join(developer_id_status(signing, run=run)['problems']))
    credentials = ['--key', key[0], '--key-id', key[1], '--issuer', key[2]]
    with TemporaryDirectory(prefix='build-manager-notary-') as directory:
        upload = path
        if path.suffix == '.app':
            upload = Path(directory) / (path.stem + '.zip')
            run(['/usr/bin/ditto', '-c', '-k', '--keepParent', str(path), str(upload)], check=True)
        elif path.suffix not in ('.zip', '.dmg', '.pkg'):
            raise SigningError('Notarize an .app, .zip, .dmg or .pkg.')
        result = run(['/usr/bin/xcrun', 'notarytool', 'submit', str(upload), *credentials, '--wait',
                      '--timeout', NOTARY_TIMEOUT, '--output-format', 'json'], capture_output=True, text=True,
                     check=False)
        try:
            answer = json.loads(result.stdout or '{}')
        except ValueError:
            answer = {}
        submission, status = answer.get('id', ''), answer.get('status', '')
        if status != 'Accepted':
            issues = ''
            if submission:
                log = run(['/usr/bin/xcrun', 'notarytool', 'log', submission, *credentials], capture_output=True,
                          text=True, check=False)
                try:
                    issues = '; '.join(f'{issue.get("path", "")}: {issue.get("message", "")}'
                                       for issue in json.loads(log.stdout or '{}').get('issues') or ())
                except ValueError:
                    issues = ''
            raise SigningError(f'Notarization of {path.name} ended {status or "without an answer"}'
                               + (f' ({submission})' if submission else '') + '. '
                               + (issues or (result.stderr or answer.get('message') or '').strip()))
        stapled = []
        if staple:
            if path.suffix == '.zip':
                unpacked = Path(directory) / 'unpacked'
                run(['/usr/bin/ditto', '-x', '-k', str(path), str(unpacked)], check=True)
                apps = sorted(unpacked.glob('*.app'))
                for app in apps:
                    run(['/usr/bin/xcrun', 'stapler', 'staple', str(app)], check=True)
                    stapled.append(app.name)
                if apps:
                    path.unlink()
                    run(['/usr/bin/ditto', '-c', '-k', '--keepParent', *map(str, apps), str(path)], check=True)
            else:
                run(['/usr/bin/xcrun', 'stapler', 'staple', str(path)], check=True)
                stapled.append(path.name)
    return dict(id=submission, status=status, stapled=stapled)


# ---- command line ---------------------------------------------------------------------------

def _hashes(pairs):
    found = {}
    for pair in pairs:
        name, _, value = pair.rpartition('=')
        if not (name and value):
            raise SigningError('Give each recorded CDHash as PATH=HASH or IDENTIFIER=HASH.')
        found[name] = value
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    arguments = commands.add_parser('xcodebuild-args', help='signing arguments for xcodebuild build or archive')
    arguments.add_argument('--distribution', action='store_true')
    arguments.add_argument('--platform', choices=['ios', 'tvos'], help="the build's platform (default: the app's)")
    export = commands.add_parser('export-options', help='write ExportOptions.plist for -exportArchive')
    export.add_argument('output', type=Path)
    export.add_argument('--automatic', action='store_true')
    export.add_argument('--method', default='app-store-connect')
    export.add_argument('--platform', choices=['ios', 'tvos'])
    sign = commands.add_parser('resign', help='sign a prebuilt app and its nested bundles')
    sign.add_argument('package', type=Path)
    sign.add_argument('output', type=Path, nargs='?', help='omit to sign an .app where it is')
    sign.add_argument('--distribution', action='store_true')
    sign.add_argument('--entitlements', type=Path, help='extra entitlements the profile must grant')
    check = commands.add_parser('verify', help='check a signed app against the signing settings')
    check.add_argument('package', type=Path)
    check.add_argument('--distribution', action='store_true')
    check.add_argument('--automatic', action='store_true',
                       help='Xcode signed it (automatic signing): accept a profile it made mid-build that passes every '
                            'other check, instead of only the one the Manager resolved')
    check.add_argument('--requirement', action='store_true', help='check designated requirements; report CDHashes')
    check.add_argument('--certificate', help='also require this signing certificate (SHA-1)')
    check.add_argument('--cdhash', action='append', default=[], metavar='PATH=HASH',
                       help='a recorded CDHash, by path from the app folder or by identifier')
    plan = commands.add_parser('check-profiles', help='check the profiles a build would use, without a package')
    plan.add_argument('--distribution', action='store_true')
    plan.add_argument('--platform', choices=['ios', 'tvos'])
    commands.add_parser('developer-id-status', help='what Developer ID signing and notarization need here')
    mac_sign = commands.add_parser('developer-id-sign', help='sign a macOS app for distribution outside the store')
    mac_sign.add_argument('app', type=Path)
    mac_sign.add_argument('output', type=Path, nargs='?', help='sign a copy here instead of in place')
    mac_sign.add_argument('--entitlements', type=Path)
    mac_check = commands.add_parser('developer-id-verify', help='check a Developer ID app and its notarization')
    mac_check.add_argument('app', type=Path)
    mac_check.add_argument('--signed-only', action='store_true', help='before notarization: skip Gatekeeper')
    mac_check.add_argument('--cdhash', action='append', default=[], metavar='PATH=HASH')
    notary = commands.add_parser('notarize', help="submit to Apple's notary service with the Manager's key")
    notary.add_argument('path', type=Path)
    notary.add_argument('--no-staple', action='store_true')
    pick = commands.add_parser('identity', help='the keychain identity to sign with')
    purpose = pick.add_mutually_exclusive_group()
    purpose.add_argument('--distribution', action='store_const', dest='purpose', const='distribution')
    purpose.add_argument('--developer-id', action='store_const', dest='purpose', const='developer-id')
    pick.add_argument('--profile', help='a profile UUID: its certificate decides')
    args = parser.parse_args(argv)
    signing = values()
    devices = json.loads(os.environ.get(DEVICES) or '[]')
    if args.command == 'xcodebuild-args':
        result = dict(argv=xcodebuild_arguments(signing, distribution=args.distribution, platform=args.platform))
    elif args.command == 'export-options':
        options = export_options(signing, automatic=args.automatic, method=args.method, platform=args.platform)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(plistlib.dumps(options))
        result = dict(output=str(args.output), options=options)
    elif args.command == 'resign':
        extra = plistlib.loads(args.entitlements.read_bytes()) if args.entitlements else None
        result = resign(args.package, args.output, signing, distribution=args.distribution, extra=extra,
                        devices=() if args.distribution else devices)
    elif args.command == 'verify':
        result = verify(args.package, signing, distribution=args.distribution, automatic=args.automatic,
                        devices=devices,
                        requirement=args.requirement, certificate=args.certificate, cdhashes=_hashes(args.cdhash))
    elif args.command == 'check-profiles':
        result = check_profiles(signing, distribution=args.distribution, platform=args.platform,
                                devices=() if args.distribution else devices)
    elif args.command == 'developer-id-status':
        result = developer_id_status(signing)
    elif args.command == 'developer-id-sign':
        result = developer_id_sign(args.app, signing, output=args.output, entitlements_file=args.entitlements)
    elif args.command == 'developer-id-verify':
        result = developer_id_verify(args.app, signing, notarized=not args.signed_only,
                                     cdhashes=_hashes(args.cdhash))
    elif args.command == 'notarize':
        result = notarize(args.path, signing, staple=not args.no_staple)
    else:
        profile = find_profile(args.profile)[1] if args.profile else None
        sha1, name = identity(profile, purpose=args.purpose or 'development', team=signing['team'])
        result = dict(sha1=sha1, name=name)
    print(json.dumps(result, default=str))
    return 1 if result.get('problems') else 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
