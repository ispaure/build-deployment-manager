# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Reusable build helpers for project build steps: headless, standard library only.

Inside a run, call a helper as a command, ``{manager_python} -m build_manager.buildkit.<helper>``
with ``PYTHONPATH={manager}``, so the plan records which Manager source ran. A project script
that imports a helper instead finds the Manager with the bootstrap in
docs/development/project-integration.md#shared-build-helpers.

Helper modules import neither Qt, project code nor commonUtils at load time.

``API_VERSION`` is MAJOR.MINOR: a minor release only adds helpers or options; a major one
may change or remove them. A project states the version it was written against with
``require`` or with ``buildkit_api`` in build-project.json.
"""
import os
from pathlib import Path

API_VERSION = '1.1'
HOME_ENVIRONMENT = 'BUILD_MANAGER_HOME'
PYTHON_ENVIRONMENT = 'BUILD_MANAGER_PYTHON'


def parse(version):
    """'MAJOR.MINOR' as a tuple of two whole numbers; ValueError otherwise."""
    parts = version.split('.') if isinstance(version, str) else ()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValueError(f'A build helper API version is MAJOR.MINOR, such as {API_VERSION!r}; got {version!r}.')
    return int(parts[0]), int(parts[1])


def compatible(minimum, available=API_VERSION):
    """Whether helpers at ``available`` serve a project written against ``minimum``."""
    wanted, have = parse(minimum), parse(available)
    return wanted[0] == have[0] and wanted[1] <= have[1]


def mismatch(minimum):
    """Why this Manager's helpers cannot serve ``minimum``, or ''."""
    if compatible(minimum):
        return ''
    side = 'the project' if parse(minimum)[0] < parse(API_VERSION)[0] else 'the Manager checkout'
    return (f'This project needs Manager build helpers {minimum}; the Manager at {home()} has '
            f'{API_VERSION}. Update {side}.')


def require(minimum):
    """Fail early, saying why, when this Manager's helpers cannot serve ``minimum``."""
    problem = mismatch(minimum)
    if problem:
        raise RuntimeError(problem)


def home():
    """The Manager checkout these helpers belong to."""
    return Path(__file__).resolve().parents[3]


def manager_python():
    """The Manager's interpreter: the running Manager's inside a run, else the checkout's venv, or None."""
    named = os.environ.get(PYTHON_ENVIRONMENT, '').strip()
    if named:
        return named
    for candidate in (home() / '.venv' / 'bin' / 'python', home() / '.venv' / 'Scripts' / 'python.exe'):
        if candidate.is_file():
            return str(candidate)
    return None
