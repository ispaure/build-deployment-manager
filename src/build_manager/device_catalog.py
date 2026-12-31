# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Editable device labels and whether each device opens the app after an install.

Selecting recipients remains a checkout decision.
"""
import configparser
import json
from pathlib import Path

from .credentials import reject_secrets
from .run_fields import parse_multiselect_ids


PLATFORM_LABELS = {'ios': 'iPhone / iPad', 'tvos': 'Apple TV', 'watchos': 'Apple Watch', 'android': 'Android'}


def recipient_platforms_by_field(descriptor):
    fields = {}
    for row in (descriptor.get('journey') or {}).get('destinations', {}).values():
        field = row.get('recipient_field')
        platforms = row.get('platforms', [])
        # Command journeys validate on the host, so they name the device platform explicitly.
        platform = row.get('device_platform') or (platforms[0] if len(platforms) == 1 else None)
        if field and platform in PLATFORM_LABELS:
            fields.setdefault(field, set()).add(platform)
    return {key: next(iter(platforms)) for key, platforms in fields.items() if len(platforms) == 1}


# Optional second section: whether the app opens on a device once Build Manager
# has installed it. A device not listed there stays closed.
OPEN_SECTION = 'open after install'
HEADER = '# One paired device per line: exact ID = display name\n'
OPEN_HEADER = ('# Open the app after Build Manager installs it: yes or no. "no" also means people\n'
               '# and agents leave the app closed unless the owner asks for that device.\n')


def read_device_catalog(path):
    """Labels and, for each listed device, whether its app opens after an install."""
    parser = configparser.ConfigParser(interpolation=None, delimiters=('=',), default_section='__defaults__')
    parser.optionxform = str
    try:
        parser.read_string(path.read_text(encoding='utf-8'))
        sections = parser.sections()
        if not sections or sections[0] != 'devices' or set(sections) - {'devices', OPEN_SECTION} or parser.defaults():
            raise ValueError(f'Expected a [devices] section, then optionally [{OPEN_SECTION}].')
        labels = dict(parser['devices'])
        for key, label in labels.items():
            parse_multiselect_ids(json.dumps([key]))
            if not label.strip() or '\n' in label:
                raise ValueError('Each device needs a one-line label.')
        reject_secrets(labels)
        opens = {}
        for key, value in (parser[OPEN_SECTION].items() if OPEN_SECTION in parser else ()):
            if key not in labels:
                raise ValueError(f'[{OPEN_SECTION}] names {key}, which is not in [devices].')
            if value.strip().lower() not in ('yes', 'no'):
                raise ValueError(f'[{OPEN_SECTION}] takes yes or no.')
            opens[key] = value.strip().lower() == 'yes'
        return labels, {key: opens.get(key, False) for key in labels}
    except (ValueError, configparser.Error) as error:
        raise ValueError(f'Invalid device catalog {path}: {error}') from error


def read_device_labels(path):
    return read_device_catalog(path)[0]


def device_names(directory):
    """{device ID: display name} from every platform's catalog; one that can't be read adds none."""
    names = {}
    for platform in PLATFORM_LABELS:
        path = Path(directory) / 'configuration' / 'devices' / (platform + '.ini')
        try:
            names.update(read_device_labels(path) if path.is_file() else {})
        except (OSError, ValueError):
            pass
    return names


def named_devices(value, names):
    """A device-list value (a JSON list of IDs, as presets save it) with each known device's name
    before its ID, or None when the value isn't a list naming any device in ``names``."""
    try:
        ids = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return None
    if (not isinstance(ids, list) or not ids or not all(isinstance(key, str) for key in ids)
            or not any(key in names for key in ids)):
        return None
    return ', '.join(f'{names[key]} ({key})' if key in names else key for key in ids)


def device_catalog_text(labels, opens):
    """The catalog file for `labels`; every device gets an explicit yes or no."""
    body = HEADER + '[devices]\n' + ''.join(f'{key} = {label}\n' for key, label in labels.items())
    body += '\n' + OPEN_HEADER + f'[{OPEN_SECTION}]\n'
    return body + ''.join(f'{key} = {"yes" if opens.get(key) else "no"}\n' for key in labels)


def merge_recipient_choices(directory, fields, rows):
    result = dict(rows)
    for field, platform in fields.items():
        path = directory / 'configuration' / 'devices' / (platform + '.ini')
        labels = read_device_labels(path) if path.is_file() else {}
        choices = result.get(field, [])
        # Keep adapter-specific metadata. The local catalog can relabel a device.
        merged = {}
        for row in choices:
            key = row['id']
            parse_multiselect_ids(json.dumps([key]))
            if key in merged or not isinstance(row.get('label'), str):
                raise ValueError('Invalid project device list.')
            label = labels.get(key, key)
            merged[key] = dict(row, label=row['label'] if label == key else label)
        for key, label in labels.items():
            merged.setdefault(key, dict(id=key, label=label))
        result[field] = list(merged.values())
    return result
