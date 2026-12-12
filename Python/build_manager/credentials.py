# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Credential material is never configuration; references remain non-secret data."""
import os
from pathlib import Path
import re

# Compiled once: plans and settings are scanned value by value, recursively.
_CREDENTIAL_VARIABLE = re.compile(r'(?:TOKEN|PASSWORD|SECRET|PRIVATE_KEY|API_KEY)$', re.I)
_SECRET_KEY = re.compile(r'(^|_)(password|passwd|token|secret|private_key|api_key|client_secret)$')
_SECRET_VALUES = (
    re.compile(r'-----BEGIN [A-Z]'),
    re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[A-Za-z0-9_-]{30,})'),
    re.compile(r'(?i)(?:bearer\s+\S+|https?://[^/\s:@]+:[^/\s@]+@)'),
)


def reject_secrets(values):
    """Raise ValueError if ``values`` holds secret-named keys, credential-shaped strings or inherited secrets."""
    inherited_credentials = tuple(
        secret for name, secret in os.environ.items()
        if _CREDENTIAL_VARIABLE.search(name) and len(secret) >= 8
    )
    _reject_secrets(values, inherited_credentials)


def _reject_secrets(values, inherited_credentials):
    if isinstance(values, dict):
        for key, value in values.items():
            name = str(key).lower().replace('-', '_').split('.')[-1]
            if _SECRET_KEY.search(name):
                raise ValueError('Store protected credential references, never secret values.')
            _reject_secrets(value, inherited_credentials)
    elif isinstance(values, (list, tuple)):
        for value in values:
            _reject_secrets(value, inherited_credentials)
    elif isinstance(values, str):
        if any(pattern.search(values) for pattern in _SECRET_VALUES):
            raise ValueError('Credential contents cannot be saved; use a protected reference.')
        if any(secret in values for secret in inherited_credentials):
            raise ValueError('An inherited credential value cannot be saved; use its environment variable name.')


def resolve_external_credential_path(path, checkout=None):
    """Signing/credential files must live outside source checkouts, even if ignored."""
    candidate = Path(path).expanduser().resolve()
    if checkout and candidate.is_relative_to(Path(checkout).resolve()):
        raise ValueError('Move credential files outside the project checkout, then select that protected reference.')
    if any((parent / '.git').exists() for parent in (candidate.parent, *candidate.parents)):
        raise ValueError('Credential files must be outside Git checkouts.')
    return candidate


def validate_settings_changes(rows, values, checkout=None):
    """Shared guard for isolated adapters and directly embedded project editors."""
    reject_secrets(values)
    for name, value in values.items():
        if name not in rows or rows[name].get('read_only'):
            raise ValueError('Unknown or read-only settings field: ' + name)
        row = rows[name]
        kind_name = name.removesuffix('_reference') + '_kind'
        reference_kind = values.get(kind_name, row.get('reference_kind', ''))
        credential = row.get('credential', False) or name.startswith(('auth.', 'signing.'))
        is_file = (name.startswith('signing.') or row.get('kind') == 'protected-file' or
                   '/' in str(value) or '\\' in str(value) or
                   str(value).endswith(('.json', '.p8', '.pem', '.p12', '.mobileprovision')))
        if value and value != row.get('value') and (row.get('kind') == 'protected-file' or
                (credential and row.get('kind') == 'reference' and is_file and
                 reference_kind not in {'environment-name', 'credential-helper'})):
            # Retain old pointers while editing unrelated fields. Never move,
            # copy or rewrite an existing credential file as a settings side effect.
            resolve_external_credential_path(value, checkout)


