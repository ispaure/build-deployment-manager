# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Project-independent operation planning and execution; no application imports."""

# Standalone tools bind the manager pin. An adapter subprocess explicitly opts
# into its project's interpreter/source roots before loading this library.
import importlib.util
import os
from pathlib import Path
import sys

# The Manager's own pinned commonUtils lives in vendor/, beside src/.
_source_root = Path(__file__).resolve().parents[2] / 'vendor'
if not (_source_root / 'commonUtils' / '__init__.py').is_file():
    raise ImportError('Initialize the pinned vendor/commonUtils submodule in the manager Git checkout.')
_context = os.environ.get('BUILD_MANAGER_DEPENDENCIES', 'manager')
if _context == 'project':
    if importlib.util.find_spec('commonUtils') is None:
        raise ImportError('Project commonUtils is unavailable; initialize this project dependency '
                          'and supply its source root before importing build_manager.')
elif _context == 'manager':
    # Preserve legacy consumers that explicitly imported their dependency first.
    # New integrations use project context so both import orders are equivalent.
    if 'commonUtils' not in sys.modules:
        sys.path.insert(0, str(_source_root))
else:
    raise ImportError('BUILD_MANAGER_DEPENDENCIES must be manager or project.')

__all__ = ['Phase', 'Plan', 'Executor']


def __getattr__(name):
    """Load the public contracts on first use (PEP 562).

    Importing any ``build_manager`` submodule runs this package first; deferring
    the executor keeps relays and adapters from paying for it. The ``models``
    and ``executor`` submodules stay reachable as attributes, as they were when
    this package imported them eagerly.
    """
    if name in ('models', 'executor'):
        return importlib.import_module(f'{__name__}.{name}')
    if name in ('Phase', 'Plan'):
        from . import models
        return getattr(models, name)
    if name == 'Executor':
        from .executor import Executor
        return Executor
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
