# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Manager-wide accounts and test machines that every project picks from. No Qt.

Accounts and machines live in configuration/shared-settings.json. Account files
are kept under credentials/<provider>/<account>/ in the Manager's folder. A
project setting still stores the plain value (a file path, Firebase project or
VM UUID); these helpers only offer the shared entries for it.
"""
import os
from pathlib import Path
import re
import shutil

from .registry import config_directory


MACHINE_KINDS = {'windows': 'Windows', 'linux': 'Linux'}
UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
# Optional account attributes beyond provider, kind and reference.
ACCOUNT_EXTRAS = {'testflight': ('key',), 'firebase': ('project_id',)}
PROVIDER_FOLDERS = {'testflight': 'app-store-connect', 'google-play': 'google-play',
                    'firebase': 'firebase', 'github': 'github'}
PROVIDER_LABELS = {'testflight': 'App Store Connect', 'google-play': 'Google Play',
                   'firebase': 'Firebase', 'github': 'GitHub'}
# Conventional project fields filled from shared entries: (section, kind/provider, attribute).
SHARED_FIELDS = {
    'auth.testflight_reference': ('accounts', 'testflight', 'reference'),
    'auth.key_reference': ('accounts', 'testflight', 'key'),
    'auth.google_play_reference': ('accounts', 'google-play', 'reference'),
    'auth.github_reference': ('accounts', 'github', 'reference'),
    'firebase.project_id': ('accounts', 'firebase', 'project_id'),
    'vm.windows': ('machines', 'windows', 'uuid'),
    'vm.fedora': ('machines', 'linux', 'uuid'),
    'vm.fedora_container_host': ('machines', 'linux', 'uuid'),
}


def shared_source(name, entry=None):
    """A row may declare "shared": "accounts:testflight:reference"; known names map by default."""
    declared = (entry or {}).get('shared')
    if isinstance(declared, str) and declared.count(':') == 2:
        return tuple(declared.split(':'))
    return SHARED_FIELDS.get(name)


def choices(values, source):
    """Return (label, value) pairs from shared settings for one project field."""
    if not source:
        return []
    section, kind, attribute = source
    rows = values.get(section, {})
    found = []
    for name, row in sorted(rows.items(), key=lambda item: item[0].casefold()):
        selector = row.get('provider') if section == 'accounts' else row.get('kind')
        value = row.get(attribute)
        if selector == kind and isinstance(value, str) and value:
            found.append((name, value))
    return found


def validate_machine(row, path='shared settings'):
    if not isinstance(row, dict) or row.get('kind') not in MACHINE_KINDS:
        raise ValueError(f'Each test machine in {path} needs a kind: windows or linux.')
    if not isinstance(row.get('uuid'), str) or not UUID.fullmatch(row['uuid'].strip('{}')):
        raise ValueError(f'Each test machine in {path} needs its Parallels VM UUID.')
    if set(row) - {'kind', 'uuid', 'notes'}:
        raise ValueError(f'Unsupported test machine fields in {path}.')


def validate_account_extras(provider, extras):
    allowed = ACCOUNT_EXTRAS.get(provider, ())
    if set(extras) - set(allowed):
        raise ValueError('Unsupported account fields for ' + PROVIDER_LABELS.get(provider, provider) + '.')
    if 'project_id' in extras and extras['project_id'] and not re.fullmatch(r'[a-z][a-z0-9-]{4,29}', extras['project_id']):
        raise ValueError('Enter a Firebase project ID such as my-project-12345.')
    if extras.get('key'):
        from .credentials import resolve_external_credential_path
        resolve_external_credential_path(extras['key'])


def account_folder(provider, name, directory=None):
    slug = re.sub(r'[^A-Za-z0-9._-]+', '-', name).strip('-.') or 'account'
    return Path(directory or config_directory()) / 'credentials' / PROVIDER_FOLDERS.get(provider, provider) / slug


def import_credential(source, provider, name, directory=None):
    """Copy an existing credential file into the Manager's private credential folder.

    Returns the stored path. A same-named different file is never overwritten.
    """
    source = Path(source).expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError('Choose an existing credential file.')
    folder = account_folder(provider, name, directory)
    target = folder / source.name
    if source == target:
        return target
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    for parent in (folder.parent, folder.parent.parent):
        os.chmod(parent, 0o700)
    if target.exists():
        if target.read_bytes() != source.read_bytes():
            raise ValueError(f'{target} already holds a different file; choose another account name.')
        return target
    shutil.copyfile(source, target)
    os.chmod(target, 0o600)
    return target
