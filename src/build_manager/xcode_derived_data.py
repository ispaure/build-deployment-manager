# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Orphaned Xcode DerivedData left behind by a checkout's disposable build trees.

Xcode keeps a DerivedData folder per project path in its shared cache, outside
every checkout, unless the build passes -derivedDataPath. A command that builds
inside a prepared workspace or another tmp/ build tree, such as CMake's Xcode
generator and its try-compile probes, leaves one folder per generated project.
Once that project is gone no build can reuse the folder, and project storage
never sees it. This finds only folders whose recorded WorkspacePath lies in
this checkout's tmp/ and no longer exists, idle for an hour, and removes them
with their info.plist as ownership proof. Headless: no Qt, no project imports.
"""
from datetime import datetime, timezone
import os
from pathlib import Path
import plistlib
import sys
import time

from .retention import allocated_bytes, linked, remove_tree

IDLE_SECONDS = 3600
_MAX_INFO_BYTES = 256 * 1024
_TEMP_ALIASES = (Path('/tmp'), Path('/private/tmp'))


def default_root():
    """Xcode's shared DerivedData folder, or None off macOS."""
    return Path.home() / 'Library/Developer/Xcode/DerivedData' if sys.platform == 'darwin' else None


def _spellings(path):
    """The path and its /tmp ↔ /private/tmp twin, without resolving generated subpaths."""
    for alias in _TEMP_ALIASES:
        if path.is_relative_to(alias):
            relative = path.relative_to(alias)
            return tuple(other / relative for other in _TEMP_ALIASES)
    return (path,)


def _workspace(folder):
    """The recorded workspace and last use, or None: missing or odd metadata proves nothing."""
    try:
        info = folder / 'info.plist'
        if linked(folder) or linked(info) or not info.is_file() or info.stat().st_size > _MAX_INFO_BYTES:
            return None
        data = plistlib.loads(info.read_bytes())
        source = Path(data['WorkspacePath'])
        if not source.is_absolute() or '..' in source.parts:
            return None
        accessed = data.get('LastAccessedDate')
        stamp = accessed.replace(tzinfo=timezone.utc).timestamp() if isinstance(accessed, datetime) else 0
        return source, max(folder.stat().st_mtime, stamp)
    except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        return None


def _missing(path):
    try:
        os.lstat(path)
        return False
    except FileNotFoundError:
        return True
    except OSError:
        return False  # Permission or I/O failures do not establish absence.


def orphaned(project_root, *, cache_root=None, now=None, idle=IDLE_SECONDS, cancelled=lambda: False):
    """Rows for DerivedData folders whose tmp/ workspace in this checkout no longer exists."""
    cache_root = default_root() if cache_root is None else Path(cache_root)
    if cache_root is None or not cache_root.is_dir() or linked(cache_root):
        return []
    scratch = [spelling / 'tmp' for spelling in _spellings(Path(project_root).absolute())]
    now = time.time() if now is None else now
    rows = []
    try:
        folders = sorted(cache_root.iterdir())
    except OSError:
        return []
    for folder in folders:
        if cancelled():
            break
        if folder.name.startswith('.') or not folder.is_dir():
            continue
        found = _workspace(folder)
        if not found:
            continue
        source, used = found
        if now - used < idle:
            continue
        if not any(spelling.is_relative_to(base) for spelling in _spellings(source) for base in scratch):
            continue
        if not all(_missing(spelling) for spelling in _spellings(source)):
            continue
        rows.append(dict(path=str(folder), workspace=str(source), allocated_bytes=allocated_bytes(folder)))
    return rows


def remove(rows, *, cancelled=lambda: False):
    """Remove reviewed rows after rechecking that each workspace is still gone."""
    removed, skipped = [], []
    for row in rows:
        if cancelled():
            skipped.append(f"{row['path']}: Stopped before removal.")
            continue
        folder = Path(row['path'])
        found = _workspace(folder)
        if not found or str(found[0]) != row['workspace'] or not all(_missing(p) for p in _spellings(found[0])):
            skipped.append(f"{folder}: Xcode build data changed or its project came back.")
            continue
        try:
            remove_tree(folder, ownership_files=('info.plist',))
            removed.append(str(folder))
        except (OSError, ValueError) as error:
            skipped.append(f'{folder}: {error}')
    return dict(removed=removed, skipped=skipped)


def sweep(project_root, *, cache_root=None, now=None, cancelled=lambda: False):
    """Find and remove this checkout's orphaned DerivedData in one step."""
    return remove(orphaned(project_root, cache_root=cache_root, now=now, cancelled=cancelled), cancelled=cancelled)
