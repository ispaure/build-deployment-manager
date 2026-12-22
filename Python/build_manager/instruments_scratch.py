# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Kernel trace scratch that xctrace and Instruments leave in the user temp folder.

Each recording writes an instruments<random>.ktrace file into the per-user
temporary folder (DARWIN_USER_TEMP_DIR, not TMPDIR, so callers cannot redirect
it) and keeps it after saving the .trace document, which no longer needs it.
A killed recording leaves it too. One profiling session can leave tens of
gigabytes. This finds only regular, unlinked files with that exact name owned
by this user, idle for 15 minutes, and only while no xctrace or Instruments
process runs: a live recording may still be writing any of them. Headless: no
Qt, no project imports.
"""
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from .retention import linked

IDLE_SECONDS = 15 * 60
NAME = re.compile(r'instruments[A-Za-z0-9]{6}\.ktrace')
RECORDERS = ('xctrace', 'Instruments')
_DARWIN_USER_TEMP_DIR = 65537  # _CS_DARWIN_USER_TEMP_DIR; os.confstr_names omits it


def default_root():
    """The per-user temporary folder recordings write to, or None off macOS."""
    if sys.platform != 'darwin':
        return None
    try:
        value = os.confstr(_DARWIN_USER_TEMP_DIR)
    except (OSError, ValueError):
        return None
    return Path(value) if value else None


def recording():
    """True when a recorder runs or its absence cannot be established."""
    for name in RECORDERS:
        try:
            found = subprocess.run(['/usr/bin/pgrep', '-x', '-U', str(os.getuid()), name],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return True
        if found.returncode == 0:
            return True
        if found.returncode != 1:
            return True
    return False


def _candidate(path, now, idle):
    """The file's allocated bytes when it is an idle leftover, else None."""
    if not NAME.fullmatch(path.name) or linked(path):
        return None
    try:
        info = path.lstat()
    except OSError:
        return None
    if not path.is_file() or info.st_uid != os.getuid() or info.st_nlink != 1:
        return None
    if now - info.st_mtime < idle:
        return None
    return getattr(info, 'st_blocks', 0) * 512 or info.st_size


def leftovers(*, temp_root=None, now=None, idle=IDLE_SECONDS, is_recording=None, cancelled=lambda: False):
    """Rows for idle kernel trace scratch; none while any recording runs."""
    temp_root = default_root() if temp_root is None else Path(temp_root)
    if temp_root is None or not temp_root.is_dir() or linked(temp_root) or (is_recording or recording)():
        return []
    now = time.time() if now is None else now
    rows = []
    try:
        entries = sorted(temp_root.iterdir())
    except OSError:
        return []
    for path in entries:
        if cancelled():
            break
        size = _candidate(path, now, idle)
        if size is not None:
            rows.append(dict(path=str(path), allocated_bytes=size))
    return rows


def remove(rows, *, now=None, idle=IDLE_SECONDS, is_recording=None, cancelled=lambda: False):
    """Remove reviewed rows after rechecking that no recording started and each is still idle."""
    removed, skipped = [], []
    if rows and (is_recording or recording)():
        return dict(removed=removed, skipped=[f"{row['path']}: A recording is running." for row in rows])
    now = time.time() if now is None else now
    for row in rows:
        path = Path(row['path'])
        if cancelled():
            skipped.append(f'{path}: Stopped before removal.')
            continue
        if _candidate(path, now, idle) is None:
            skipped.append(f'{path}: Trace scratch changed or is gone.')
            continue
        try:
            path.unlink()
            removed.append(str(path))
        except OSError as error:
            skipped.append(f'{path}: {error}')
    return dict(removed=removed, skipped=skipped)


def sweep(*, temp_root=None, now=None, is_recording=None, cancelled=lambda: False):
    """Find and remove idle kernel trace scratch in one step."""
    rows = leftovers(temp_root=temp_root, now=now, is_recording=is_recording, cancelled=cancelled)
    outcome = remove(rows, now=now, is_recording=is_recording, cancelled=cancelled)
    gone = set(outcome['removed'])
    return dict(outcome, regained=sum(row['allocated_bytes'] for row in rows if row['path'] in gone))
