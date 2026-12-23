# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""This checkout's ``build_recipes``, the helpers project scripts import, loaded by its path.

Loaded from this checkout's file, not from whatever ``build_recipes`` the import path finds,
so the version checked against a project's ``recipes_api`` is this Manager's own.
"""
import importlib.util
from pathlib import Path
import sys

PATH = Path(__file__).resolve().parents[1] / 'build_recipes' / '__init__.py'


def recipes():
    loaded = sys.modules.get('build_recipes')
    if loaded is not None and Path(getattr(loaded, '__file__', '') or '').resolve() == PATH:
        return loaded
    spec = importlib.util.spec_from_file_location('build_manager._build_recipes', PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
