# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Reusable build helpers that project scripts import from the Manager checkout.

Standard library only, and it imports neither ``build_manager`` nor ``commonUtils``,
so a project's own interpreter and dependencies stay its own. Locate it with the
bootstrap in docs/development/project-integration.md#shared-build-helpers: inside a
run, the Manager names its checkout in ``BUILD_MANAGER_HOME``; outside one, the
checkout beside the project's, ``../build-deployment-manager``.

``API_VERSION`` is MAJOR.MINOR: a minor release only adds helpers; a major one may
change or remove them. A project states the version it was written against with
``require`` or with ``recipes_api`` in build-project.json.
"""
import os
from pathlib import Path

API_VERSION = '1.0'
HOME_ENVIRONMENT = 'BUILD_MANAGER_HOME'
CLI_ENVIRONMENT = 'BUILD_MANAGER_CLI'


def parse(version):
    """'MAJOR.MINOR' as a tuple of two whole numbers; ValueError otherwise."""
    parts = str(version).split('.') if isinstance(version, str) else ()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValueError(f'A helper API version is MAJOR.MINOR, such as {API_VERSION!r}; got {version!r}.')
    return int(parts[0]), int(parts[1])


def compatible(minimum, available=API_VERSION):
    """Whether helpers at ``available`` serve a project written against ``minimum``."""
    wanted, have = parse(minimum), parse(available)
    return wanted[0] == have[0] and wanted[1] <= have[1]


def require(minimum):
    """Fail early, and say why, when this Manager's helpers cannot serve ``minimum``."""
    if not compatible(minimum):
        raise RuntimeError(f'This project needs Manager build helpers {minimum}; the Manager at '
                           f'{home()} has {API_VERSION}. Update that Manager checkout'
                           + (' or the project.' if parse(minimum)[0] < parse(API_VERSION)[0] else '.'))


def home():
    """The Manager checkout these helpers came from."""
    return Path(__file__).resolve().parents[2]


def manager_cli():
    """The running Manager's build-manager command inside a run, else the checkout's, or None."""
    named = os.environ.get(CLI_ENVIRONMENT, '').strip()
    if named:
        return named
    for candidate in (home() / '.venv' / 'bin' / 'build-manager', home() / '.venv' / 'Scripts' / 'build-manager.exe'):
        if candidate.is_file():
            return str(candidate)
    return None
