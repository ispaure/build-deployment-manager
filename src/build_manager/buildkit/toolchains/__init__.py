# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Pinned toolchains shared by every project, kept in the Manager's shared tools folder.

Each toolchain is fetched once per exact version into ``<shared tools>/<toolchain>/<key>/``
and reused by every project that asks for it. Nothing is installed system-wide.
"""
import os
from pathlib import Path
import sys

SHARED_ENVIRONMENT = 'BUILD_MANAGER_SHARED_TOOLS'


def shared_directory():
    """The Manager's shared tools folder (``BUILD_MANAGER_SHARED_TOOLS`` overrides it)."""
    explicit = os.environ.get(SHARED_ENVIRONMENT, '').strip()
    if explicit:
        return Path(explicit)
    if sys.platform == 'darwin':
        base = Path.home() / 'Library/Caches'
    elif os.name == 'nt':
        base = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'Cache'
    else:
        base = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
    return base / 'BuildDeploymentManager' / 'tools' / 'shared'
