# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Apple development signing and iCloud settings that any project can opt into.

A project declares, in build-project.json::

    "apple_signing": {"bundle_id": "com.example.game", "icloud": true}

`icloud_container` may override the container, which otherwise is
`iCloud.<bundle_id>`: one container per app, so each app's saves stay apart.
`entitlements` lists boolean capabilities the app needs, such as
`com.apple.developer.kernel.extended-virtual-addressing`. Those in
CAPABILITIES are switches in the Apple signing section, and the declaration
only sets their defaults; any other name is always requested.

The Manager then shows an "Apple signing" section in Project settings, keeps
its values (`apple.*`) in the project's private settings file, and works out
which installed development profile Xcode's automatic signing will use. Builds
receive the result: bridge projects as `apple_signing` in each request, command
projects as `apple.*` keys in BUILD_MANAGER_SETTINGS. Projects still own their
builders and verify the signed app themselves.

⚠️ Automatic signing prefers a profile made for the exact app ID over a team
wildcard (`TEAM.*`). A wildcard has no iCloud container, so pinning it builds
an app without iCloud. Automatic choice avoids that; a pinned profile that
Xcode would not use is reported in the status row.

Adding a test device needs no visit to the Apple Developer site. When a
connected iPhone or iPad is missing from the profile, or the profile lacks the
iCloud container, `build_values` lets Xcode's automatic signing register the
device and regenerate its own profile (`refresh`), then resolves again. Xcode
talks to Apple with the App Store Connect API key the Manager stores for the
team (the TestFlight account), so nobody has to stay signed in to Xcode ›
Settings › Accounts; an account signed in there is only the fallback. Builds
receive the same key as `xcodebuild_authentication` (`apple.xcodebuild_authentication`
for command projects): arguments to add next to -allowProvisioningUpdates.

Apps with extensions (share, widgets, widget actions) or a watch app declare each extra
bundle in `targets`: `{"name": "widget", "bundle_id": "<app id>.widget"}`, optionally with
`platform` ("ios", "watchos" or "tvos"), `icloud`, `entitlements`, `app_groups` and `keychain_groups`.
The app itself may set `platform` ("ios" or "tvos"). A tvOS target of an iOS app may share the
app's bundle ID (one App ID, a separate tvOS profile); bundles are told apart by bundle ID and
platform family, iOS with its watch apps or tvOS.
`app_groups` (`group.…` identifiers) and `keychain_groups` (without the team prefix) may be
declared for the app itself too. Each target gets its own profile, refresh, status and
verification; builds receive them as `targets`. Installed App Store distribution profiles for
the app and its targets come as `distribution` ({bundle_id: profile UUID}), for TestFlight
exports. buildkit.signing turns all of this into xcodebuild arguments, export options,
re-signing and verification.

The team and the profile style also have a general (host-wide) default, kept in the
Manager's configuration (`configuration/apple-signing.json`, set with `build-manager settings
apple`). A project without its own team inherits it; the Apple signing rows and the build
values say where each came from: the project, the general setting or the Manager default.

Current Xcode cannot see iPhones and iPads on iOS 16 and older, so it cannot
register them. A run's recipient connected by USB (see legacy_ios) is still
checked against the profile; one missing from it is reported with the Apple
Developer page where it is added once by hand, after which a refresh covers it.
A device the run does not install to never joins the profile's requirements,
however it is connected: an old device that cannot be registered fails nobody's build.
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile
import time

PREFIX = 'apple.'
SECTION = 'Apple signing'
AUTOMATIC = 'automatic'
FIELDS = {'bundle_id', 'platform', 'icloud', 'icloud_container', 'entitlements', 'app_groups', 'keychain_groups', 'targets',
          'signed_choice'}
# The run inputs of the operations in signed_choice. iCloud shares its project setting's name, which is its default.
SIGNED, ICLOUD = 'apple.signed', 'apple.icloud'
TARGET_FIELDS = {'name', 'bundle_id', 'platform', 'icloud', 'icloud_container', 'entitlements', 'app_groups',
                 'keychain_groups'}
PLATFORMS = ('ios', 'watchos', 'tvos')
APP_PLATFORMS = ('ios', 'tvos')
# The builds a bundle belongs to: an iOS app embeds its watch apps; a tvOS app is built on its own.
FAMILIES = dict(ios='ios', watchos='ios', tvos='tvos')
# The Platform names Apple writes into the profiles that can sign each platform.
PROFILE_PLATFORMS = dict(ios={'iOS'}, watchos={'iOS', 'watchOS'}, tvos={'tvOS'})
TARGET_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,39}')
APP_GROUP = re.compile(r'group\.[A-Za-z0-9][A-Za-z0-9.-]{0,154}')
APP_GROUPS = 'com.apple.security.application-groups'
KEYCHAIN_GROUPS = 'keychain-access-groups'
ENTITLEMENT = re.compile(r'com\.apple\.developer\.[a-z0-9.-]+')
BUNDLE = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,154}')
TEAM = re.compile(r'[A-Z0-9]{10}')
UUID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
PROFILE_DIRECTORIES = ('Library/Developer/Xcode/UserData/Provisioning Profiles',
                       'Library/MobileDevice/Provisioning Profiles')
CONTAINERS = 'com.apple.developer.icloud-container-identifiers'
SERVICES = 'com.apple.developer.icloud-services'
# Capabilities a project can switch on or off in its Apple signing settings.
CAPABILITIES = {
    'com.apple.developer.kernel.extended-virtual-addressing': (
        'apple.extended_addressing', 'Extended Virtual Addressing',
        'Lets the app map memory above the normal iOS address limit. Needed when the app reserves '
        'guest or emulator memory at a fixed high address; without it that reservation fails on '
        'some iPhones.'),
    'com.apple.developer.kernel.increased-memory-limit': (
        'apple.increased_memory', 'Increased Memory Limit',
        'Asks iOS for a higher memory limit before the app is terminated for using too much memory.'),
}
_cache = {}
_refreshed = {}
REFRESH_RETRY = 600  # seconds before retrying a refresh that failed


def spec(descriptor):
    """Return the validated `apple_signing` declaration, or None when the project has none."""
    declared = descriptor.get('apple_signing')
    if declared is None:
        return None
    if not isinstance(declared, dict) or set(declared) - FIELDS or 'bundle_id' not in declared:
        raise ValueError('apple_signing declares bundle_id, and optionally platform, icloud, icloud_container, '
                         'entitlements, app_groups, keychain_groups, targets and signed_choice.')
    result = _bundle(declared, 'apple_signing')
    platform = declared.get('platform', 'ios')
    if platform not in APP_PLATFORMS:
        raise ValueError('apple_signing.platform must be ios or tvos.')
    result['platform'] = platform
    operations = declared.get('signed_choice', [])
    if (not isinstance(operations, list) or any(not isinstance(name, str) or not name for name in operations)
            or len(set(operations)) != len(operations)):
        raise ValueError('apple_signing.signed_choice lists the operations that can also build unsigned.')
    result['signed_choice'] = tuple(operations)
    targets = declared.get('targets', [])
    if not isinstance(targets, list):
        raise ValueError('apple_signing.targets must be a list.')
    names, rows, seen = set(), [], {(result['bundle_id'], FAMILIES[platform])}
    for index, target in enumerate(targets):
        where = f'apple_signing.targets[{index}]'
        if not isinstance(target, dict) or set(target) - TARGET_FIELDS or not {'name', 'bundle_id'} <= set(target):
            raise ValueError(where + ' declares name and bundle_id, and optionally platform, icloud, icloud_container, '
                             'entitlements, app_groups and keychain_groups.')
        if not isinstance(target['name'], str) or not TARGET_NAME.fullmatch(target['name']) or target['name'] in names:
            raise ValueError(where + '.name must be a unique identifier such as "widget".')
        names.add(target['name'])
        row = _bundle(target, where)
        kind = target.get('platform', platform)
        if kind not in PLATFORMS or (platform == 'tvos' and kind != 'tvos'):
            raise ValueError(where + '.platform must be ios, watchos or tvos; a tvOS app has only tvOS targets.')
        shares = kind == 'tvos' and platform == 'ios' and row['bundle_id'] == result['bundle_id']
        if not (shares or row['bundle_id'].startswith(result['bundle_id'] + '.')):
            raise ValueError(where + '.bundle_id must start with the app\'s bundle ID and a dot '
                             '(a tvOS target may share it).')
        if (row['bundle_id'], FAMILIES[kind]) in seen:
            raise ValueError(where + ' repeats a bundle ID on the same platform.')
        seen.add((row['bundle_id'], FAMILIES[kind]))
        rows.append(dict(row, name=target['name'], platform=kind))
    return dict(result, targets=tuple(rows))


def _bundle(declared, where):
    """The signing needs of one bundle: the app or one of its targets."""
    if not isinstance(declared['bundle_id'], str) or not BUNDLE.fullmatch(declared['bundle_id']):
        raise ValueError(where + '.bundle_id must be a bundle identifier.')
    if type(declared.get('icloud', False)) is not bool:
        raise ValueError(where + '.icloud must be true or false.')
    container = declared.get('icloud_container', 'iCloud.' + declared['bundle_id'])
    if not isinstance(container, str) or not re.fullmatch(r'iCloud\.' + BUNDLE.pattern, container):
        raise ValueError(where + '.icloud_container must start with iCloud.')
    entitlements = declared.get('entitlements', [])
    if not isinstance(entitlements, list) or not all(isinstance(key, str) and ENTITLEMENT.fullmatch(key)
                                                     for key in entitlements):
        raise ValueError(where + '.entitlements must list com.apple.developer.* capability names.')
    groups = declared.get('app_groups', [])
    if not isinstance(groups, list) or not all(isinstance(group, str) and APP_GROUP.fullmatch(group) for group in groups):
        raise ValueError(where + '.app_groups must list group.* identifiers.')
    keychain = declared.get('keychain_groups', [])
    if not isinstance(keychain, list) or not all(isinstance(group, str) and BUNDLE.fullmatch(group) for group in keychain):
        raise ValueError(where + '.keychain_groups must list keychain group names without the team prefix.')
    return dict(bundle_id=declared['bundle_id'], icloud=declared.get('icloud', False), container=container,
                entitlements=tuple(entitlements), app_groups=tuple(groups), keychain_groups=tuple(keychain))


def run_fields(descriptor):
    """The Signed and iCloud sync inputs of the operations that offer the choice; [] when none does."""
    declared = spec(descriptor)
    if not declared or not declared['signed_choice']:
        return []
    operations = list(declared['signed_choice'])
    icloud = dict(id=ICLOUD, label='iCloud sync', kind='switch', default='on' if declared['icloud'] else 'off',
                  operations=operations, enabled_when={SIGNED: 'on'},
                  description="Sign with this app's own iCloud container, " + declared['container'] + '.')
    if not declared['icloud']:
        icloud['unavailable'] = 'This project has no iCloud container.'
    return [dict(id=SIGNED, label='Signed', kind='switch', default='on', operations=operations,
                 description="Sign with the project's Apple team. An unsigned build has no iCloud sync."), icloud]


def run_defaults(descriptor, path):
    """{input: 'on' or 'off'} where the project's own setting decides a run input's default."""
    declared = spec(descriptor)
    if not declared or not declared['signed_choice'] or not declared['icloud']:
        return {}
    return {ICLOUD: 'on' if saved_values(declared, path)[0][ICLOUD] else 'off'}


def run_choice(descriptor, operation, overrides):
    """build_values arguments for a run's signing inputs. ``operation`` is None for a delivery.

    Raises when the run asks for an unsigned build, or one without iCloud, where that is not offered.
    """
    declared = spec(descriptor)
    chosen = {name: overrides[name] for name in (SIGNED, ICLOUD) if name in (overrides or {})}
    if not declared or not declared['signed_choice'] or not chosen:
        return {}
    if operation not in declared['signed_choice']:
        if 'off' in chosen.values():
            raise ValueError('Signed and iCloud sync can only be turned off for '
                             + ', '.join(declared['signed_choice']) + '. A delivery is always signed.')
        return {}
    result = dict(signed=chosen.get(SIGNED, 'on') == 'on')
    if ICLOUD in chosen:
        result['icloud'] = chosen[ICLOUD] == 'on'
    return result


GENERAL_ENVIRONMENT = 'BUILD_MANAGER_APPLE_SIGNING'
STYLES = (AUTOMATIC,)
ORIGINS = dict(project='private project settings', general='Manager general setting', default='Manager default')


def general_path():
    """The general Apple signing defaults: BUILD_MANAGER_APPLE_SIGNING, else the Manager's configuration."""
    named = os.environ.get(GENERAL_ENVIRONMENT, '').strip()
    if named:
        return Path(named)
    from .registry import config_directory
    return config_directory() / 'configuration' / 'apple-signing.json'


def general(path=None):
    """{'apple.team': ..., 'apple.profile': 'automatic'} saved host-wide; {} when none is."""
    from .profiles import load_profile
    path = Path(path) if path else general_path()
    if not path.is_file():
        return {}
    saved = load_profile(path) or {}
    result = {}
    if isinstance(saved.get('apple.team'), str) and TEAM.fullmatch(saved['apple.team']):
        result['apple.team'] = saved['apple.team']
    if saved.get('apple.profile') in STYLES:
        result['apple.profile'] = saved['apple.profile']
    return result


def save_general(*, team=None, style=None, path=None):
    """Set the host-wide team (an empty string clears it) or profile style; return the saved values."""
    from .profiles import save_json
    path = Path(path) if path else general_path()
    values = general(path)
    if team is not None:
        if team and not TEAM.fullmatch(team):
            raise ValueError('An Apple team ID is 10 capital letters and digits.')
        if team:
            values['apple.team'] = team
        else:
            values.pop('apple.team', None)
    if style is not None:
        if style not in STYLES:
            raise ValueError('The general profile style is ' + ' or '.join(STYLES) + '; pin a profile per project.')
        values['apple.profile'] = style
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    save_json(path, dict(schema=1, values=values))
    return values


def project_rows(registry, general_values=None):
    """Each registered project that declares apple_signing: its team and profile style, and their origins."""
    from .registry import read_project_descriptor
    rows = []
    for key, row in sorted(registry.read()['projects'].items(), key=lambda item: item[1]['name'].casefold()):
        try:
            declared = spec(read_project_descriptor(row['root'])[0])
        except (OSError, ValueError, KeyError):
            continue
        if not declared:
            continue
        origins, path = {}, registry.path.parent / row['name'] / 'profile.json'
        used, _ = saved_values(declared, path, origins=origins, general_values=general_values)
        rows.append(dict(project=row['name'], key=key, profile_path=str(path), team=used['apple.team'],
                         team_origin=origins['apple.team'], profile=used['apple.profile'],
                         profile_origin=origins['apple.profile']))
    return rows


def reset_project(registry, key, names=('apple.team', 'apple.profile')):
    """Drop a project's own team or profile so it inherits the general setting again."""
    from .registry import read_project_descriptor
    row = registry.read()['projects'][key]
    descriptor = read_project_descriptor(row['root'])[0]
    save(descriptor, registry.path.parent / row['name'] / 'profile.json', {}, resets=tuple(names))


def defaults(declared):
    values = {'apple.team': '', 'apple.profile': AUTOMATIC}
    if declared['icloud']:
        values['apple.icloud'] = True
    for key, (name, _, _) in CAPABILITIES.items():
        values[name] = key in declared.get('entitlements', ())
    return values


def wanted_entitlements(declared, values):
    """The capabilities this project's device builds request: switched-on ones, then any other declared."""
    chosen = [key for key, (name, _, _) in CAPABILITIES.items()
              if values.get(name, key in declared.get('entitlements', ()))]
    return chosen + [key for key in declared.get('entitlements', ()) if key not in CAPABILITIES]


def inherited(declared, general_values=None):
    """The values a project gets without its own: the general setting over the Manager defaults."""
    values, origins = defaults(declared), {}
    for name, value in (general() if general_values is None else general_values).items():
        values[name], origins[name] = value, 'general'
    return values, origins


def saved_values(declared, path, *, origins=None, general_values=None):
    """The project's `apple.*` values, inheriting the general setting, then the defaults, for unsaved ones.

    ``origins``, when given, is filled with project, general or default for each name.
    """
    from .profiles import load_profile
    saved = load_profile(path) if path and Path(path).exists() else {}
    values, sources = inherited(declared, general_values)
    for name, default in list(values.items()):
        if name in saved and type(saved[name]) is type(default):
            values[name], sources[name] = saved[name], 'project'
    if origins is not None:
        origins.update({name: sources.get(name, 'default') for name in values})
    return values, {name for name in values if name in saved}


def installed_profiles():
    """Read every installed development profile; unreadable files are skipped."""
    result = []
    if sys.platform != 'darwin':
        return result
    for directory in PROFILE_DIRECTORIES:
        for path in sorted((Path.home() / directory).glob('*.mobileprovision')):
            key = (str(path), path.stat().st_mtime_ns)
            if key not in _cache:
                try:
                    data = plistlib.loads(subprocess.check_output(
                        ['/usr/bin/security', 'cms', '-D', '-i', str(path)], stderr=subprocess.DEVNULL))
                except (OSError, subprocess.CalledProcessError, plistlib.InvalidFileException):
                    _cache[key] = None
                else:
                    _cache[key] = describe(path.stem, data)
            if _cache[key]:
                result.append(_cache[key])
    return result


def describe(uuid, data):
    entitlements = data.get('Entitlements', {})
    expires = data.get('ExpirationDate')
    if isinstance(expires, datetime.datetime) and expires.tzinfo is None:
        expires = expires.replace(tzinfo=datetime.timezone.utc)
    services = entitlements.get(SERVICES, [])
    devices = data.get('ProvisionedDevices', [])
    if data.get('ProvisionsAllDevices'):
        kind = 'enterprise'
    elif entitlements.get('get-task-allow') is True:
        kind = 'development'
    else:
        kind = 'ad-hoc' if devices else 'app-store'
    return dict(uuid=data.get('UUID', uuid), name=data.get('Name', ''), kind=kind,
                team=(data.get('TeamIdentifier') or [''])[0], platforms=list(data.get('Platform', [])),
                app_groups=list(entitlements.get(APP_GROUPS, [])),
                keychain_groups=list(entitlements.get(KEYCHAIN_GROUPS, [])),
                app_id=entitlements.get('application-identifier', ''), expires=expires,
                created=data.get('CreationDate') if isinstance(data.get('CreationDate'), datetime.datetime) else None,
                containers=list(entitlements.get(CONTAINERS, [])),
                cloudkit='CloudKit' in services or services == '*',
                devices=len(data.get('ProvisionedDevices', [])), all_devices=bool(data.get('ProvisionsAllDevices')),
                udids=[udid.replace('-', '').upper() for udid in data.get('ProvisionedDevices', [])],
                flags=sorted(key for key, value in entitlements.items() if value is True),
                certificates=[hashlib.sha1(bytes(certificate)).hexdigest().upper()
                              for certificate in data.get('DeveloperCertificates', [])])


def fits(row, declared, team):
    """Whether profile ``row`` grants every capability, App Group, keychain group and the iCloud
    container ``declared`` asks for."""
    keychain = row.get('keychain_groups', [])
    return (all(key in row.get('flags', []) for key in declared.get('entitlements', ()))
            and all(group in row.get('app_groups', []) for group in declared.get('app_groups', ()))
            and (not declared.get('icloud') or has_icloud(row, declared['container']))
            and (f'{team}.*' in keychain or all(f'{team}.{group}' in keychain
                                                for group in declared.get('keychain_groups', ()))))


def _stamp(value):
    if not isinstance(value, datetime.datetime):
        return 0
    return (value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)).timestamp()


def candidates(declared, team, profiles, now=None, kind='development'):
    """Unexpired profiles of ``kind`` that can sign this app for this team, best first.

    Exact app IDs before the team wildcard, as Xcode prefers; then profiles that grant everything
    the app declares; then the latest to expire, then the newest.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    exact, wildcard = team + '.' + declared['bundle_id'], team + '.*'
    platforms = PROFILE_PLATFORMS[declared.get('platform', 'ios')]
    rows = [row for row in profiles if row['app_id'] in (exact, wildcard) and row.get('kind', 'development') == kind
            and (not row.get('platforms') or platforms & set(row['platforms']))
            and (row['expires'] is None or row['expires'] > now)]
    return sorted(rows, key=lambda row: (row['app_id'] != exact, not fits(row, declared, team),
                                         not has_icloud(row, declared['container']),
                                         -_stamp(row['expires']), -_stamp(row.get('created'))))


def has_icloud(row, container):
    return container in row['containers'] and row['cloudkit']


def resolve(declared, values, profiles=None, now=None):
    """Work out the profile and iCloud container a device build will be signed with.

    Returns team, bundle_id, profile (UUID or ''), profile_name, icloud_container
    ('' when off or unavailable) and problems, a list of sentences for the person.
    """
    team, chosen = values.get('apple.team', ''), values.get('apple.profile', AUTOMATIC)
    wants_icloud = declared['icloud'] and values.get('apple.icloud', True)
    result = dict(team=team, bundle_id=declared['bundle_id'], profile='', profile_name='',
                  icloud_container='', entitlements=wanted_entitlements(declared, values),
                  app_groups=list(declared.get('app_groups', ())),
                  keychain_groups=list(declared.get('keychain_groups', ())), problems=[])
    if not team:
        result['problems'].append('Enter the Apple development team ID.')
        return result
    profiles = installed_profiles() if profiles is None else profiles
    usable = candidates(declared, team, profiles, now)
    if chosen == AUTOMATIC:
        row = usable[0] if usable else None
        if not row:
            result['problems'].append('No unexpired ' + ('tvOS ' if declared.get('platform') == 'tvos' else '') +
                                      'development profile for ' + team + '.' + declared['bundle_id'] +
                                      ' is installed. Build once in Xcode with this team, or download it in '
                                      'Xcode › Settings › Accounts.')
    else:
        row = next((row for row in profiles if row['uuid'].lower() == chosen.lower()), None)
        if not row:
            result['problems'].append('Profile ' + chosen + ' is not installed.')
        elif row not in usable:
            result['problems'].append('Profile ' + chosen + ' is expired or is not for this app and team.')
            row = None
        elif usable[0]['app_id'] != row['app_id']:
            result['problems'].append('Xcode will sign with ' + usable[0]['uuid'] + ', made for this app, '
                                      'not the chosen team wildcard. Choose Automatic or that profile.')
    if row:
        result['profile'], result['profile_name'] = row['uuid'], row['name']
    missing = [key for key in result['entitlements'] if row and key not in row.get('flags', [])]
    if missing:
        result['problems'].append('The profile lacks ' + ', '.join(missing) + '. Let the Manager refresh it, '
                                  'or add the capability to the App ID in Xcode or the Apple Developer site.')
    groups = [group for group in declared.get('app_groups', ()) if row and group not in row.get('app_groups', [])]
    if groups:
        result['problems'].append('The profile lacks the App Groups ' + ', '.join(groups) + '. Let the Manager '
                                  'refresh it, or add them to the App ID in Xcode or the Apple Developer site.')
    if wants_icloud and row:
        if has_icloud(row, declared['container']):
            result['icloud_container'] = declared['container']
        else:
            result['problems'].append('The profile has no ' + declared['container'] + ' CloudKit container. '
                                      'Add the iCloud capability with that container to the App ID in Xcode '
                                      'or the Apple Developer site, then refresh the profile.')
    return result


def status_text(declared, resolved):
    if resolved['problems']:
        return ' '.join(resolved['problems'])
    parts = [resolved['profile_name'] or resolved['profile'], resolved['profile']]
    if declared['icloud']:
        parts.append('iCloud ' + resolved['icloud_container'] if resolved['icloud_container'] else 'iCloud off')
    return ' · '.join(parts)


def rows(descriptor, path, profiles=None):
    """Project settings rows for the Apple signing section; {} when the project has none."""
    declared = spec(descriptor)
    if not declared:
        return {}
    values, saved = saved_values(declared, path)
    profiles = installed_profiles() if profiles is None else profiles
    team = values['apple.team']
    usable = candidates(declared, team, profiles) if team else []
    choices = [AUTOMATIC, *[row['uuid'] for row in usable]]
    if values['apple.profile'] not in choices:
        choices.append(values['apple.profile'])  # keep a pinned, now unusable profile visible
    listing = '; '.join(row['uuid'][:8] + ' = ' + (row['name'] or row['app_id']) +
                        (' (iCloud)' if has_icloud(row, declared['container']) else '') for row in usable)
    result = {
        'apple.team': dict(label='Apple development team ID', kind='text',
            description='The 10-character team ID shown in Xcode › Settings › Accounts.'),
        'apple.profile': dict(label='Development profile', kind='text', choices=choices,
            description='Automatic uses the installed profile Xcode will sign with: the one made for ' +
                        declared['bundle_id'] + ' before a team wildcard. ' +
                        (('Installed: ' + listing + '.') if listing else '')),
    }
    if declared['icloud']:
        result['apple.icloud'] = dict(label='iCloud saves', kind='bool',
            description='Sign device builds with this app\'s own iCloud container, ' + declared['container'] + '.')
    for name, label, description in CAPABILITIES.values():
        result[name] = dict(label=label, kind='bool', description=description + ' The Manager has Xcode add it '
                            'to the App ID and the development profile when it is on.')
    default, default_origins = inherited(declared)
    for name, row in result.items():
        fallback = ORIGINS[default_origins.get(name, 'default')]
        row.update(value=values[name], section=SECTION,
                   origin=ORIGINS['project'] if name in saved else fallback,
                   reset=dict(value=default[name], origin=fallback, overridden=name in saved))
    resolved = resolve(declared, values, profiles)
    result['apple.status'] = dict(value=status_text(declared, resolved), section=SECTION, read_only=True,
                                  label='Device signing', origin='installed profiles',
                                  description='What the next device build will be signed with.')
    return result


def save(descriptor, path, changes, resets=()):
    """Save `apple.*` changes and resets into the private settings file, beside project values."""
    declared = spec(descriptor)
    names = {*changes, *resets}
    if not names:
        return
    allowed = inherited(declared)[0] if declared else {}
    if names - set(allowed):
        raise ValueError('Unknown or read-only settings field: ' + ', '.join(sorted(names - set(allowed))))
    for name, value in changes.items():
        if type(value) is not type(allowed[name]):
            raise ValueError(name + ' has the wrong type.')
    if changes.get('apple.team') and not TEAM.fullmatch(changes['apple.team']):
        raise ValueError('An Apple team ID is 10 capital letters and digits.')
    if changes.get('apple.profile', AUTOMATIC) != AUTOMATIC and not UUID.fullmatch(changes['apple.profile']):
        raise ValueError('Choose Automatic or an installed profile UUID.')
    from .profiles import load_profile, save_json
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Bridge adapters write the same file under this lock (profile.lock).
    with path.with_suffix('.lock').open('a') as lock:
        try:
            import fcntl
        except ImportError:
            fcntl = None
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        saved = dict(load_profile(path)) if path.exists() else {}
        for name, value in changes.items():
            if value == allowed[name]:
                saved.pop(name, None)
            else:
                saved[name] = value
        for name in resets:
            saved.pop(name, None)
        save_json(path, dict(schema=1, values=saved))


def connected_devices(legacy=None):
    """UDIDs of the physical iPhones and iPads connected to this Mac now (cable or network).

    `legacy` is the already-read list of USB devices on iOS 16 and older, if any.
    """
    if sys.platform != 'darwin':
        return []
    with tempfile.TemporaryDirectory() as directory:
        listing = Path(directory) / 'devices.json'
        try:
            subprocess.run(['/usr/bin/xcrun', 'devicectl', 'list', 'devices', '--json-output', str(listing)],
                           capture_output=True, timeout=60)
            devices = json.loads(listing.read_text()).get('result', {}).get('devices', [])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return []
    found = []
    for device in devices:
        hardware, connection = device.get('hardwareProperties', {}), device.get('connectionProperties', {})
        if (hardware.get('platform') == 'iOS' and hardware.get('reality') == 'physical'
                and connection.get('pairingState') == 'paired' and connection.get('tunnelState') == 'connected'
                and hardware.get('udid')):
            found.append(hardware['udid'])
    legacy = legacy_devices() if legacy is None else legacy
    return found + [udid for udid in legacy if udid not in found]


DEVICES_PAGE = 'https://developer.apple.com/account/resources/devices/add'


def legacy_devices():
    """UDIDs of USB-connected devices on iOS 16 and older, which Xcode can no longer register itself."""
    from . import legacy_ios
    try:
        return [row['UniqueDeviceID'] for row in legacy_ios.devices() if legacy_ios.is_legacy(row)]
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return []


def run_devices(descriptor, values):
    """{platform: [UDID]}: the devices a run installs to, the recipients of its selected destinations.

    ``values`` is the run's request: a journey names its destinations in ``intent``, a saved run's
    delivery at the top level; a journey with no device destination installs to none, whatever
    its recipient fields still hold. A request that names no destinations at all counts every
    recipient field it fills. Fields are mapped to platforms as the device catalog does.
    """
    from .device_catalog import recipient_platforms_by_field
    from .run_fields import parse_multiselect_ids
    declared = (descriptor.get('journey') or {}).get('destinations', {})
    intent = values.get('intent') or {}
    chosen = values['destinations'] if 'destinations' in values else intent.get('destinations')
    overrides = values.get('run_overrides') or {}
    fields = ({declared[name]['recipient_field'] for name in chosen
               if declared.get(name, {}).get('recipient_field')} if chosen is not None else
              {field for field in recipient_platforms_by_field(descriptor) if field in overrides})
    platforms = recipient_platforms_by_field(descriptor)
    found = {}
    for field in sorted(fields):
        try:
            udids = parse_multiselect_ids(overrides.get(field, '[]'))
        except ValueError:
            continue
        platform = platforms.get(field) or field.split('.')[-1]
        found.setdefault(platform, []).extend(udid for udid in udids if udid not in found.get(platform, []))
    return found


def _same_device(first, second):
    return first.replace('-', '').upper() == second.replace('-', '').upper()


def unregistered(resolved, devices, profiles):
    """The devices among `devices` that the resolved profile does not cover."""
    row = next((row for row in profiles if row['uuid'] == resolved['profile']), None)
    if not row or row['all_devices']:
        return []
    return [udid for udid in devices if udid.replace('-', '').upper() not in row.get('udids', [])]


SEED_PROJECT = """// !$*UTF8*$!
{
\tarchiveVersion = 1;
\tclasses = {};
\tobjectVersion = 56;
\tobjects = {
\t\t5EED00000000000000000001 = {isa = PBXBuildFile; fileRef = 5EED00000000000000000002; };
\t\t5EED00000000000000000002 = {isa = PBXFileReference; lastKnownFileType = sourcecode.c.objc; path = main.m; sourceTree = "<group>"; };
\t\t5EED00000000000000000003 = {isa = PBXFileReference; explicitFileType = wrapper.application; includeInIndex = 0; path = Seed.app; sourceTree = BUILT_PRODUCTS_DIR; };
\t\t5EED00000000000000000004 = {isa = PBXGroup; children = (5EED00000000000000000002, 5EED00000000000000000005); sourceTree = "<group>"; };
\t\t5EED00000000000000000005 = {isa = PBXGroup; children = (5EED00000000000000000003); name = Products; sourceTree = "<group>"; };
\t\t5EED00000000000000000006 = {isa = PBXSourcesBuildPhase; buildActionMask = 2147483647; files = (5EED00000000000000000001); runOnlyForDeploymentPostprocessing = 0; };
\t\t5EED00000000000000000007 = {isa = PBXNativeTarget; buildConfigurationList = 5EED0000000000000000000B; buildPhases = (5EED00000000000000000006); buildRules = (); dependencies = (); name = Seed; productName = Seed; productReference = 5EED00000000000000000003; productType = "com.apple.product-type.application"; };
\t\t5EED00000000000000000008 = {isa = PBXProject; attributes = {TargetAttributes = {5EED00000000000000000007 = {ProvisioningStyle = Automatic; }; }; }; buildConfigurationList = 5EED0000000000000000000A; compatibilityVersion = "Xcode 14.0"; mainGroup = 5EED00000000000000000004; productRefGroup = 5EED00000000000000000005; projectDirPath = ""; projectRoot = ""; targets = (5EED00000000000000000007); };
\t\t5EED00000000000000000009 = {isa = XCBuildConfiguration; buildSettings = {SDKROOT = %(sdk)s; %(deployment)s; }; name = Release; };
\t\t5EED0000000000000000000C = {isa = XCBuildConfiguration; buildSettings = {CODE_SIGN_ENTITLEMENTS = Seed.entitlements; CODE_SIGN_STYLE = Automatic; CODE_SIGN_IDENTITY = "Apple Development"; DEVELOPMENT_TEAM = %(team)s; GENERATE_INFOPLIST_FILE = YES; PRODUCT_BUNDLE_IDENTIFIER = "%(bundle_id)s"; PRODUCT_NAME = Seed; SDKROOT = %(sdk)s; TARGETED_DEVICE_FAMILY = "%(family)s"; }; name = Release; };
\t\t5EED0000000000000000000A = {isa = XCConfigurationList; buildConfigurations = (5EED00000000000000000009); defaultConfigurationName = Release; };
\t\t5EED0000000000000000000B = {isa = XCConfigurationList; buildConfigurations = (5EED0000000000000000000C); defaultConfigurationName = Release; };
\t};
\trootObject = 5EED00000000000000000008;
}
"""
# What the seed builds for each platform: SDK, deployment setting, device family and destination.
SEED_PLATFORMS = {
    'ios': dict(sdk='iphoneos', deployment='IPHONEOS_DEPLOYMENT_TARGET = 17.0', family='1,2',
                destination='generic/platform=iOS'),
    'watchos': dict(sdk='watchos', deployment='WATCHOS_DEPLOYMENT_TARGET = 10.0', family='4',
                    destination='generic/platform=watchOS'),
    'tvos': dict(sdk='appletvos', deployment='TVOS_DEPLOYMENT_TARGET = 17.0', family='3',
                 destination='generic/platform=tvOS'),
}


# The seed platforms that build to device destinations, registering each with the team.
DEVICE_SEEDS = ('ios', 'tvos')


def authentication_key(team, directory=None):
    """xcodebuild's App Store Connect key arguments for `team`, or [] when none is stored.

    The key is the TestFlight account's (`credentials/app-store-connect/<team>/testflight-auth.json`);
    with a single stored account, that one. The file holds the key's path, ID and issuer ID, never the key.
    """
    from .shared_resources import account_folder
    folder = account_folder('testflight', team, directory)
    candidates = [folder / 'testflight-auth.json'] if TEAM.fullmatch(team or '') else []
    if not (candidates and candidates[0].is_file()):
        candidates = sorted(folder.parent.glob('*/testflight-auth.json'))
        if len(candidates) != 1:
            return []
    try:
        auth = json.loads(candidates[0].read_text())
        key = Path(auth['key_path']).expanduser()
        key_id, issuer = str(auth['key_id']), str(auth['issuer_id'])
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if not (key.is_file() and key_id and issuer):
        return []
    return ['-authenticationKeyPath', str(key), '-authenticationKeyID', key_id, '-authenticationKeyIssuerID', issuer]


def refresh(bundle_id, team, container='', devices=(), timeout=300, entitlements=(), app_groups=(), platform='ios'):
    """Have Xcode register `devices` and (re)make its development profile for `bundle_id`.

    Builds a one-file app with automatic signing: Xcode adds the devices to the
    team, enables the iCloud container on the App ID when one is given, and
    installs a fresh "iOS Team Provisioning Profile". Each name in
    `entitlements` is requested too, so Xcode enables that capability on the App
    ID. `app_groups` are requested the same way. For a watchOS or tvOS bundle the seed is
    built for that platform. `devices` are the destinations for an iOS or tvOS seed (iPhones
    and iPads, or Apple TVs), so building to each registers it with the team; a watchOS seed
    builds for the generic destination. Returns '' on success, otherwise a sentence for the person.
    """
    if sys.platform != 'darwin':
        return 'Profiles can only be refreshed on a Mac.'
    if not (BUNDLE.fullmatch(bundle_id) and TEAM.fullmatch(team)):
        return 'Refreshing a profile needs a bundle identifier and a team ID.'
    with tempfile.TemporaryDirectory(prefix='apple-profile-') as directory:
        root = Path(directory)
        (root / 'Seed.xcodeproj').mkdir()
        seed = SEED_PLATFORMS[platform]
        (root / 'Seed.xcodeproj' / 'project.pbxproj').write_text(
            SEED_PROJECT % dict(team=team, bundle_id=bundle_id, **seed))
        (root / 'main.m').write_text('int main(int argc, char *argv[]) { return 0; }\n')
        requested = {key: True for key in entitlements}
        if container:
            requested.update({CONTAINERS: [container], SERVICES: ['CloudKit']})
        if app_groups:
            requested[APP_GROUPS] = list(app_groups)
        (root / 'Seed.entitlements').write_bytes(plistlib.dumps(requested))
        destinations = ['id=' + udid for udid in devices] if platform in DEVICE_SEEDS else []
        key = authentication_key(team)

        def build(destination, key):
            return subprocess.run(
                ['/usr/bin/xcrun', 'xcodebuild', '-project', str(root / 'Seed.xcodeproj'), '-scheme', 'Seed',
                 '-configuration', 'Release', '-destination', destination, '-derivedDataPath', str(root / 'build'),
                 '-allowProvisioningUpdates', '-allowProvisioningDeviceRegistration', *key, 'build'],
                cwd=root, capture_output=True, text=True, timeout=timeout)

        built = refused = False
        change = _change(entitlements, app_groups, container)
        # Each device, so Xcode registers it. When none can be reached (one paired only over the
        # network may not be), the generic destination still makes the profile change: a refresh
        # where nothing was built is not a success.
        queue = list(destinations) or [seed['destination']]
        while queue:
            destination = queue.pop(0)
            try:
                result = build(destination, key)
                if result.returncode and key and _refused_key(result.stdout + result.stderr):
                    # Xcode's signing service refused the key: the account signed in to Xcode may do.
                    refused, key = True, []
                    result = build(destination, key)
            except (OSError, subprocess.TimeoutExpired):
                return 'Xcode did not finish refreshing the development profile.'
            if result.returncode:
                output = result.stdout + result.stderr
                if _no_account(output) and _account_unreadable(output):
                    return account_unreadable_message(bundle_id, change)
                if refused and _no_account(output):
                    return refused_key_message(bundle_id, change)
                if _no_account(output):
                    return ('Add an App Store Connect API key to the TestFlight account (or sign in to Xcode › '
                            'Settings › Accounts) so Xcode can refresh the development profile.')
                if destination != seed['destination'] and _unreachable(output):
                    if not (queue or built):
                        queue.append(seed['destination'])
                    continue  # a device that cannot be reached: the others, or the generic build, still count
                return 'Xcode could not refresh the development profile for ' + bundle_id + '.'
            built = True
    return ''


def _no_account(output):
    return 'No Accounts' in output or 'No account' in output


def _account_unreadable(output):
    """An Apple ID is signed in to Xcode, but the keychain would not hand over its credentials.

    macOS answers -25308 "User interaction is not allowed" while the screen is locked. xcodebuild then
    goes on to say "No Accounts", as if nobody had signed in.
    """
    return 'Failed to load credentials for' in output and (
        '-25308' in output or 'User interaction is not allowed' in output)


def _unreachable(output):
    return 'not connected' in output or 'Unable to find a destination' in output


def _refused_key(output):
    """Xcode's signing service turned the App Store Connect API key away."""
    return any(text in output for text in ('Authentication failed', 'bearer token', 'NOT_AUTHORIZED',
                                           'Unable to authenticate'))


def _change(entitlements, app_groups, container):
    """What the refresh asked Xcode to add to the App ID, in words."""
    parts = []
    if app_groups:
        parts.append('the App Groups ' + ', '.join(app_groups))
    if container:
        parts.append('the iCloud container ' + container)
    if entitlements:
        parts.append('the capabilities ' + ', '.join(entitlements))
    return ' and '.join(parts)


def account_unreadable_message(bundle_id, change=''):
    """Why the account signed in to Xcode could not be used: its credentials were locked away."""
    what = ' to add ' + change if change else ''
    return ('Xcode could not update the development profile for ' + bundle_id + what + ': an Apple ID is '
            'signed in to Xcode, but macOS would not let the build read it. That happens while this Mac is '
            'locked. Unlock the Mac, then build again. You do not need to sign in to Xcode again.')


def refused_key_message(bundle_id, change=''):
    """Why Xcode could not refresh the profile when its signing service refused the API key.

    The same key may still work for TestFlight uploads (App Store Connect's own API), so the
    sentence never calls it revoked or expired: Xcode's automatic signing is what refused it.
    """
    what = ' to add ' + change if change else ''
    return ('Xcode could not update the development profile for ' + bundle_id + what + ': its automatic '
            'signing refused the App Store Connect API key ("Authentication failed"), and no Apple ID is '
            'signed in to Xcode to try instead. This does not mean the key is revoked: App Store Connect '
            'can still accept it for TestFlight uploads. Sign in to Xcode › Settings › Accounts with an '
            'Apple ID of the team, or add it on the Apple Developer site, then build again.')


def needs_refresh(declared, resolved, devices, profiles):
    """Why the automatic profile should be regenerated, or '' when it already fits."""
    row = next((row for row in profiles if row['uuid'] == resolved['profile']), None)
    if not row:
        return 'missing'
    missing = [udid for udid in devices if udid.replace('-', '').upper() not in row.get('udids', [])]
    if missing and not row['all_devices']:
        return 'devices'
    if declared['icloud'] and not resolved['icloud_container']:
        return 'icloud'
    if any(key not in row.get('flags', []) for key in declared.get('entitlements', ())):
        return 'capabilities'
    if any(group not in row.get('app_groups', []) for group in declared.get('app_groups', ())):
        return 'capabilities'
    if 'certificates' in row and resolved.get('team') and newest_certificate(resolved['team']) not in (
            '', *row['certificates']):
        return 'certificate'
    return ''


def newest_certificate(team):
    """SHA-1 of the Apple Development identity builds sign with (the newest for ``team``), or ''."""
    from .buildkit import signing
    try:
        return signing.identity(purpose='development', team=team)[0]
    except signing.SigningError:
        return ''


def unsigned_values(declared, values, origins):
    """What an unsigned build receives: nothing to sign with, and nothing only a signature can grant.

    The team and its App Store Connect key stay, for a project that signs its Mac app for
    Developer ID as a separate step.
    """
    nothing = dict(profile='', icloud_container='', entitlements=[], app_groups=[], keychain_groups=[],
                   problems=[], distribution_profile='')
    team = values['apple.team']
    return dict(nothing, signed=False, team=team, bundle_id=declared['bundle_id'], platform=declared['platform'],
                targets=[dict(nothing, name=target['name'], bundle_id=target['bundle_id'], platform=target['platform'])
                         for target in declared['targets']],
                distribution={}, xcodebuild_authentication=authentication_key(team) if team else [],
                origins=dict(team=origins['apple.team'], profile=origins['apple.profile']))


def build_values(descriptor, path, *, refresh=True, devices=None, signed=True, icloud=None):
    """The resolved signing a build receives, or None when the project has no Apple signing.

    ``refresh=False`` resolves from the installed profiles only, never asking Xcode for new
    ones: what a tool run by hand outside a Manager run reads. ``devices`` is the run's
    {platform: [UDID]} recipients (see run_devices): an iOS profile must cover the selected
    iPhones and iPads, and a tvOS profile the selected Apple TVs; a profile that misses one is
    remade by building to it, which registers it with the team. Other connected devices are
    not required, but see cover_listed: listed devices are added when Xcode can. Only without
    ``devices`` (outside a run) does the iOS profile have to cover every connected iPhone and iPad.

    ``signed`` and ``icloud`` are the run's own choice (see run_choice); ``icloud=None`` follows the
    project setting. The result says ``signed`` only for a project that offers the choice.
    """
    selected = devices
    declared = spec(descriptor)
    if not declared:
        return None
    origins = {}
    values, _ = saved_values(declared, path, origins=origins)
    if not signed:
        return unsigned_values(declared, values, origins)
    if icloud is not None and declared['icloud']:
        values = dict(values, **{ICLOUD: icloud})
    team = values['apple.team']
    resolved = resolve(declared, values)
    legacy = devices = None
    if refresh and team and values['apple.profile'] == AUTOMATIC:
        if selected is not None:
            devices = list(selected.get('ios', ()))
            legacy = [udid for udid in legacy_devices() if any(_same_device(udid, wanted) for wanted in devices)] \
                if devices else []
        else:
            legacy = legacy_devices()
            devices = connected_devices(legacy)

        def covered(platform):
            return devices if platform == 'ios' else list((selected or {}).get('tvos', ())) if platform == 'tvos' else []
        wants_icloud = declared['icloud'] and values.get('apple.icloud', True)
        resolved = _refreshed_resolution(dict(declared, icloud=wants_icloud), values, resolved,
                                         covered(declared['platform']), platform=declared['platform'])
        if selected is not None:
            resolved = cover_listed(dict(declared, icloud=wants_icloud), values, resolved,
                                    platform=declared['platform'])
        for udid in unregistered(resolved, legacy, installed_profiles()):
            resolved['problems'].append('Xcode cannot register device ' + udid + ' (iOS 16 or older). Add it once at '
                                        + DEVICES_PAGE + ', then build again so the profile is refreshed.')
    values_out = {key: resolved[key] for key in ('team', 'bundle_id', 'profile', 'icloud_container', 'entitlements',
                                                 'app_groups', 'keychain_groups', 'problems')}
    store = {}
    if team:
        profiles = installed_profiles()
        store = {(bundle['bundle_id'], bundle['platform']): app_store_profile(bundle, team, profiles)
                 for bundle in (declared, *declared['targets'])}
    if declared['signed_choice']:
        values_out['signed'] = True
    values_out.update(platform=declared['platform'],
                      distribution_profile=store.get((declared['bundle_id'], declared['platform']), ''))
    targets = []
    for target in declared['targets']:
        # A target follows the app's team and always uses automatic signing; its capabilities are declared.
        target_values = {'apple.team': team, 'apple.profile': AUTOMATIC, 'apple.icloud': target['icloud']}
        row = resolve(target, target_values)
        if team and devices is not None:
            row = _refreshed_resolution(target, target_values, row, covered(target['platform']),
                                        platform=target['platform'])
            if selected is not None:
                row = cover_listed(target, target_values, row, platform=target['platform'])
        targets.append(dict({key: row[key] for key in ('bundle_id', 'profile', 'icloud_container', 'entitlements',
                                                       'app_groups', 'keychain_groups', 'problems')},
                            name=target['name'], platform=target['platform'],
                            distribution_profile=store.get((target['bundle_id'], target['platform']), '')))
        values_out['problems'] = values_out['problems'] + [target['name'] + ': ' + problem
                                                           for problem in row['problems']]
    values_out['targets'] = targets
    values_out['distribution'] = distribution_profiles(declared, team) if team else {}
    values_out['xcodebuild_authentication'] = authentication_key(team) if team else []
    # Where the team and profile came from: project, general (host-wide) or default.
    values_out['origins'] = dict(team=origins['apple.team'], profile=origins['apple.profile'])
    return values_out


def listed_devices(platform):
    """The Manager's own devices of a platform (Manager settings › Devices)."""
    from .device_catalog import read_device_labels
    from .device_inventory import catalog_path
    from .registry import config_directory
    path = catalog_path(config_directory(), platform)
    try:
        return list(read_device_labels(path)) if path.is_file() else []
    except (OSError, ValueError):
        return []


def reachable_devices(devices):
    """Those of `devices` that Xcode can build to now; an unreadable device list means none."""
    from .apple_devices import device_json
    try:
        rows = device_json(['list', 'devices'], timeout=20)['devices']
    except (OSError, KeyError, RuntimeError, subprocess.SubprocessError):
        return []
    ready = {(row.get('hardwareProperties') or {}).get('udid') for row in rows
             if (row.get('connectionProperties') or {}).get('tunnelState') != 'unavailable'
             and (row.get('connectionProperties') or {}).get('pairingState') == 'paired'}
    return [udid for udid in devices if udid in ready]


COVER_RETRY = 6 * 3600  # a listed device Xcode would not add is not tried on every build


def _cover_record():
    from .registry import cache_directory
    return cache_directory() / 'apple-listed-devices.json'


def cover_listed(declared, values, resolved, *, platform):
    """Also cover the listed devices this run does not install to, so a later install needs no rebuild.

    Registering one reachable device makes Xcode remake the profile with every device of the
    team, the offline ones included. Building for a device that is away changes nothing, so
    with none in reach this does nothing. It never adds a problem: an unselected device that is
    away, or that Xcode cannot register, must not fail the build.
    """
    if platform not in DEVICE_SEEDS or not resolved.get('profile'):
        return resolved
    missing = unregistered(resolved, listed_devices(platform), installed_profiles())
    if not missing:
        return resolved
    from .profiles import load_profile, save_json
    path = _cover_record()
    try:
        tried = load_profile(path) or {}
    except (OSError, ValueError):
        tried = {}
    prefix = values['apple.team'] + '/' + declared['bundle_id'] + '/' + platform + '/'
    missing = [udid for udid in missing if time.time() - float(tried.get(prefix + udid, 0) or 0) >= COVER_RETRY]
    for udid in reachable_devices(missing):
        problem = refresh(declared['bundle_id'], values['apple.team'],
                          declared['container'] if declared['icloud'] else '', (udid,),
                          entitlements=tuple(resolved['entitlements']), app_groups=declared.get('app_groups', ()),
                          platform=platform)
        latest = resolve(declared, values)
        if not unregistered(latest, [udid], installed_profiles()):
            return latest  # the remade profile holds every registered device
        print('Signing does not cover the listed device ' + udid + ' yet; it is not part of this run.'
              + (' ' + problem if problem else ''), file=sys.stderr, flush=True)
        tried[prefix + udid] = time.time()
        try:
            save_json(path, dict(schema=1, values=tried))
        except (OSError, ValueError):
            pass
    return resolved


def _refreshed_resolution(declared, values, resolved, devices, *, platform='ios'):
    """Let Xcode remake the automatic profile when it misses a device or capability, then resolve again."""
    wanted = tuple(resolved['entitlements'])
    reason = needs_refresh(dict(declared, entitlements=wanted), resolved, devices, installed_profiles())
    key = (declared['bundle_id'], values['apple.team'], tuple(sorted(devices)), declared['icloud'], wanted,
           tuple(declared.get('app_groups', ())), platform)
    if reason and time.monotonic() - _refreshed.get(key, -REFRESH_RETRY) >= REFRESH_RETRY:
        _refreshed[key] = time.monotonic()
        problem = refresh(declared['bundle_id'], values['apple.team'],
                          declared['container'] if declared['icloud'] else '', devices,
                          entitlements=wanted, app_groups=declared.get('app_groups', ()), platform=platform)
        resolved = resolve(declared, values)
        if problem and problem not in resolved['problems']:
            # Why the refresh failed comes first: the profile's own gaps follow from it.
            resolved['problems'].insert(0, problem)
    return resolved


def app_store_profile(bundle, team, profiles, now=None):
    """UUID of the newest installed App Store profile for this bundle and its platform, or ''.

    Only exact app IDs count: a distribution profile for a team wildcard cannot carry iCloud
    or App Groups. Profiles that grant everything the bundle declares come first (see
    ``candidates``): Xcode's own "Team Store" profile often lacks capabilities a hand-made one adds.
    When none fits, the best one is still returned, and check-profiles names what it lacks.
    """
    rows = [row for row in candidates(bundle, team, profiles, now, kind='app-store')
            if row['app_id'] == team + '.' + bundle['bundle_id']]
    return rows[0]['uuid'] if rows else ''


def distribution_profiles(declared, team, profiles=None, now=None):
    """{bundle_id: UUID} of the App Store profiles of the app's own platform family.

    A bundle without one is left out; an export with automatic signing or a refreshed
    download fills it in. Each bundle row also carries its own as `distribution_profile`,
    which covers a tvOS target that shares the app's bundle ID.
    """
    profiles = installed_profiles() if profiles is None else profiles
    family = FAMILIES[declared.get('platform', 'ios')]
    found = {}
    for bundle in (declared, *declared.get('targets', ())):
        uuid = FAMILIES[bundle.get('platform', 'ios')] == family and app_store_profile(bundle, team, profiles, now)
        if uuid:
            found[bundle['bundle_id']] = uuid
    return found


def main(argv=None):
    """`python -m build_manager.apple_signing BUNDLE_ID TEAM [--icloud] [--refresh]`: print what a build would use."""
    import argparse
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('bundle_id')
    parser.add_argument('team')
    parser.add_argument('--icloud', action='store_true')
    parser.add_argument('--profile', default=AUTOMATIC)
    parser.add_argument('--entitlement', action='append', default=[],
                        help='a boolean capability the profile must carry (repeatable)')
    parser.add_argument('--refresh', action='store_true',
                        help='first let Xcode register the connected devices and remake the profile')
    args = parser.parse_args(argv)
    declared = spec(dict(apple_signing=dict(bundle_id=args.bundle_id, icloud=args.icloud,
                                            entitlements=args.entitlement)))
    values = {'apple.team': args.team, 'apple.profile': args.profile, 'apple.icloud': args.icloud}
    if args.refresh:
        problem = refresh(args.bundle_id, args.team, declared['container'] if args.icloud else '',
                          connected_devices(), entitlements=wanted_entitlements(declared, values))
        if problem:
            print(problem, file=sys.stderr)
    print(json.dumps(resolve(declared, values), indent=2))


if __name__ == '__main__':
    main()
