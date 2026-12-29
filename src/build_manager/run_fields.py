# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Project-declared, non-secret inputs captured for one reviewed run."""
import re
import json
from .credentials import reject_secrets
from .identifiers import IDENTIFIER


SWITCH = ('on', 'off')


def validate_fields(fields, capabilities, journey=None):
    if not isinstance(fields, list):
        raise ValueError('Run fields must be a list.')
    seen=set()
    for row in fields:
        if (not isinstance(row, dict) or not isinstance(row.get('id'), str)
                or not IDENTIFIER.fullmatch(row['id']) or row['id'] in seen
                or row.get('kind','text') not in {'text','multiline','multiselect','choice','switch'}
                or not isinstance(row.get('label'),str) or not row['label']):
            raise ValueError('Run fields need unique IDs, labels and supported input kinds.')
        for key in ('operations','destinations'):
            if not isinstance(row.get(key,[]),list) or any(not isinstance(v,str) for v in row.get(key,[])):
                raise ValueError('Run field applicability must be declared as lists of names.')
        if type(row.get('workflow_option', False)) is not bool:
            raise ValueError('Workflow-wide input applicability must be a boolean.')
        if 'single_recipient' in row and (type(row['single_recipient']) is not bool
                                          or row.get('kind') != 'multiselect'):
            raise ValueError('Single-recipient mode must be a boolean on a recipient field.')
        if any(value not in capabilities['operations'] for value in row.get('operations',[])):
            raise ValueError('Run field has an unsupported operation.')
        if any(value not in (journey or {}).get('destinations',{}) for value in row.get('destinations',[])):
            raise ValueError('Run field has an unsupported destination.')
        if row.get('kind') == 'choice':
            options = row.get('options')
            if (not isinstance(options, dict) or not options or
                    any(not isinstance(k, str) or not k or not isinstance(v, str) or not v for k, v in options.items())
                    or row.get('default') not in options):
                raise ValueError('Choice inputs need named options and a declared default.')
        if row.get('kind') == 'switch' and row.get('default') not in SWITCH:
            raise ValueError('Switch inputs default to "on" or "off".')
        if not isinstance(row.get('unavailable', ''), str) or not isinstance(row.get('enabled_when', {}), dict):
            raise ValueError('enabled_when maps input IDs to values, and unavailable is a reason in words.')
        seen.add(row['id'])
    for row in fields:
        # A condition names another plain input, so there is never a chain or a loop to resolve.
        for name, value in row.get('enabled_when', {}).items():
            other = next((item for item in fields if item['id'] == name), None)
            if other is None or name == row['id'] or other.get('enabled_when') or not isinstance(value, str):
                raise ValueError('enabled_when must name another input that has no condition of its own.')
    reject_secrets(fields)
    for name, row in (journey or {}).get('destinations', {}).items():
        if row.get('package_variants') and not any(
                field['id'] == row['package_field'] and field.get('kind') == 'choice'
                and name in field.get('destinations', [])
                and field.get('default') == row['package_default']
                and set(field.get('options', {})) == set(row['package_variants']) for field in fields):
            raise ValueError('Package variants must match a declared choice input.')
        key = row.get('recipient_field')
        if key and not any(field['id'] == key and field.get('kind') == 'multiselect'
                           and name in field.get('destinations', []) for field in fields):
            raise ValueError('Delivery recipient fields must name a declared multiselect input.')


def validate_overrides(fields, values):
    if not isinstance(values,dict):
        raise ValueError('Run overrides must be a mapping.')
    allowed={row['id'] for row in fields}
    if set(values)-allowed or any(not isinstance(value,str) or len(value)>20000 for value in values.values()):
        raise ValueError('Only declared text inputs can be overridden for this run.')
    reject_secrets(values)
    for row in fields:
        if row.get('kind') == 'choice' and row['id'] in values and values[row['id']] not in row['options']:
            raise ValueError('Choose a declared option for ' + row['label'] + '.')
        if row.get('kind') == 'switch' and row['id'] in values and values[row['id']] not in SWITCH:
            raise ValueError(row['label'] + ' is on or off.')
        if row.get('kind') == 'multiselect' and row['id'] in values:
            recipients = parse_multiselect_ids(values[row['id']])
            if row.get('single_recipient') and len(recipients) > 1:
                raise ValueError('Choose one recipient for ' + row['label'] + '.')
    return dict(values)


def disabled_reason(fields, row, values):
    """Why an input has no effect now, or ''. ``values`` lacks inputs left at their default."""
    if row.get('unavailable'):
        return row['unavailable']
    rows = {item['id']: item for item in fields}
    unmet = [rows[name]['label'] for name, wanted in row.get('enabled_when', {}).items()
             if values.get(name, rows[name].get('default', '')) != wanted]
    return 'Needs ' + ' and '.join(unmet) + '.' if unmet else ''


def applied_values(fields, values):
    """``values`` without the inputs that have no effect; a preset still keeps what they held."""
    rows = {row['id']: row for row in fields}
    return {name: value for name, value in values.items() if not disabled_reason(fields, rows[name], values)}


def parse_multiselect_ids(value):
    try:
        rows = json.loads(value)
    except (ValueError, TypeError) as error:
        raise ValueError('Choose specific device IDs from the list or add a paired device ID.') from error
    if (not isinstance(rows, list) or len(rows) > 50 or any(not isinstance(key, str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}', key) for key in rows)
            or len(set(rows)) != len(rows)):
        raise ValueError('Choose up to 50 distinct device IDs using letters, numbers, dots, colons or hyphens.')
    return rows


selection_ids = parse_multiselect_ids  # Compatibility for project adapters.
