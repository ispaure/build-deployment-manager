# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Declared settings for command projects: repository defaults, private overrides.

`build-project.json` names each setting and its default. Edits from Project
settings go to the project's private profile beside its registration, which
also keeps values other manager features own (devices, SDK paths). Commands
receive the effective values as JSON in BUILD_MANAGER_SETTINGS.
"""
import json
import re

from .profiles import load_profile, save_json

ENVIRONMENT = 'BUILD_MANAGER_SETTINGS'
NAME = re.compile(r'[a-z][a-z0-9_]*\.[a-z0-9_.]*[a-z0-9]')
FIELDS = {'value', 'label', 'description', 'read_only', 'choices', 'kind'}
KINDS = {'text', 'multiline', 'reference', 'directory'}
DEFAULT_ORIGIN = 'build-project.json default'
PROFILE_ORIGIN = 'private project settings'


def entries(descriptor):
    """Return validated declarations, expanding `"name": value` shorthand."""
    declared = descriptor.get('settings', {})
    if not isinstance(declared, dict):
        raise ValueError('Command settings must map names to defaults.')
    result = {}
    for name, entry in declared.items():
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError('Name command settings as lowercase section.field: ' + repr(name))
        entry = entry if isinstance(entry, dict) else {'value': entry}
        if set(entry) - FIELDS or 'value' not in entry:
            raise ValueError('Unsupported command setting field: ' + name)
        value = entry['value']
        if type(value) not in (str, int, bool):
            raise ValueError(name + ' must default to text, a whole number or true/false.')
        if type(entry.get('read_only', False)) is not bool:
            raise ValueError(name + ': read_only must be true or false.')
        if entry.get('kind', 'text') not in KINDS or (type(value) is not str and 'kind' in entry):
            raise ValueError(name + ': kind must be one of ' + ', '.join(sorted(KINDS)) + ' for a text value.')
        choices = entry.get('choices')
        if choices is not None and (not isinstance(choices, list) or value not in choices
                                    or any(type(choice) is not type(value) for choice in choices)):
            raise ValueError(name + ': choices must list values of the default type, including the default.')
        for key in ('label', 'description'):
            if not isinstance(entry.get(key, ''), str):
                raise ValueError(name + ': ' + key + ' must be text.')
        result[name] = entry
    from .credentials import reject_secrets
    reject_secrets({name: entry['value'] for name, entry in result.items()})
    return result


def coerce(name, entry, value):
    expected = type(entry['value'])
    if type(value) is not expected:
        if expected is int and isinstance(value, str) and value.strip().lstrip('-').isdecimal():
            value = int(value)
        else:
            raise ValueError(name + ' must be ' + {str: 'text', int: 'a whole number', bool: 'true or false'}[expected] + '.')
    if entry.get('choices') and value not in entry['choices']:
        raise ValueError(name + ' must be one of: ' + ', '.join(map(str, entry['choices'])) + '.')
    return value


# Reference settings that an empty default leaves to the Apple team's stored App Store Connect key.
TEAM_KEY_FIELDS = ('auth.testflight_reference',)


def team_key(saved, directory=None):
    """The stored App Store Connect key file of the project's Apple team, else the general team's.

    Returns (path, team), or ('', team) when that team has no stored key.
    """
    from .apple_signing import TEAM, general
    from .shared_resources import account_folder
    team = saved.get('apple.team') if isinstance(saved.get('apple.team'), str) else ''
    if not TEAM.fullmatch(team):
        team = general().get('apple.team', '')
    if not team:
        return '', ''
    path = account_folder('testflight', team, directory) / 'testflight-auth.json'
    return (str(path), team) if path.is_file() else ('', team)


def effective(descriptor, profile):
    declared = entries(descriptor)
    saved = load_profile(profile) if profile else {}
    values, sources = {}, {}
    for name, entry in declared.items():
        if name in saved:
            values[name], sources[name] = coerce(name, entry, saved[name]), PROFILE_ORIGIN
        else:
            values[name], sources[name] = entry['value'], DEFAULT_ORIGIN
    for name in TEAM_KEY_FIELDS:
        if sources.get(name) == DEFAULT_ORIGIN and values[name] == '' and declared[name].get('kind') == 'reference':
            path, team = team_key(saved)
            if path:
                values[name], sources[name] = path, f'Apple team {team}’s stored App Store Connect key'
    return values, sources


def view(descriptor, profile):
    """Rows for Project settings, in the shape adapters return."""
    declared = entries(descriptor)
    if not declared:
        return {}
    values, sources = effective(descriptor, profile)
    rows = {}
    for name, entry in declared.items():
        kind = entry.get('kind') or {bool: 'bool', int: 'int'}.get(type(entry['value']), 'text')
        row = dict(value=values[name], origin=sources[name], kind=kind, read_only=entry.get('read_only', False))
        for key in ('label', 'description', 'choices'):
            if key in entry:
                row[key] = entry[key]
        if not row['read_only']:
            row['reset'] = dict(value=entry['value'], origin=DEFAULT_ORIGIN, overridden=sources[name] == PROFILE_ORIGIN)
        if kind == 'reference':
            from .settings import reference_status
            row['origin'] += ' · ' + reference_status(values[name])
        rows[name] = row
    if profile:
        rows['config.profile'] = dict(value=str(profile), origin='local configuration file', read_only=True,
            section='Local settings', label='Private project settings file',
            description='Save writes project settings here, outside the repository. '
                        'Defaults stay in build-project.json.')
    return rows


def save(descriptor, profile, changes, resets=()):
    if not profile:
        raise ValueError('This project has no private settings file.')
    declared = entries(descriptor)
    for name in [*changes, *resets]:
        if name not in declared or declared[name].get('read_only'):
            raise ValueError('Unknown or read-only settings field: ' + name)
    saved = dict(load_profile(profile))
    for name, value in changes.items():
        value = coerce(name, declared[name], value)
        # Saving the default clears the override so later default changes apply.
        inherited = team_key(saved)[0] if name in TEAM_KEY_FIELDS and declared[name]['value'] == '' else None
        if value == declared[name]['value'] or (inherited and value == inherited):
            saved.pop(name, None)
        else:
            saved[name] = value
    for name in resets:
        saved.pop(name, None)
    from .credentials import reject_secrets
    reject_secrets(saved)
    save_json(profile, dict(schema=1, values=saved))
    return {}


def environment(descriptor, profile, devices=None, **signing):
    """The settings a project command receives; ``devices`` is {platform: [UDID]} of the run's recipients.

    ``signing`` is the run's own Apple signing choice (apple_signing.run_choice).
    """
    from .apple_signing import build_values
    apple = build_values(descriptor, profile, devices=devices, **signing)
    if not entries(descriptor) and apple is None:
        return {}
    values = effective(descriptor, profile)[0] if entries(descriptor) else {}
    if apple is not None:
        # apple.team, apple.profile ('' when none is usable), apple.icloud_container ('' = off).
        values.update({'apple.' + key: value for key, value in apple.items()})
    return {ENVIRONMENT: json.dumps(values, sort_keys=True)}
