"""A host free-space floor for source captures.

A command project's plan copies its checkout into a fresh workspace, often several gigabytes.
Before that copy, when the volume holding the project's runs has less free space than the
machine's floor (``admission.min_free_gb`` in scheduler settings; 0 turns it off), the Manager
applies command-storage retention: this project first, then the other registered command
projects whose runs share the volume. Retention removes only what it would remove after a run,
never a workspace an open, held or unreadable run needs. If the volume is still under the floor,
the preparation is refused with what was tried, so nothing fills the disk mid-build.
"""

import os
from pathlib import Path
import shutil

GB = 10**9


def floor_bytes(directory=None):
    from .scheduler import machine_settings
    return int(machine_settings(directory)['admission']['min_free_gb'] * GB)


def free_bytes(path):
    path = Path(path)
    while not path.exists() and path != path.parent:
        path = path.parent
    return shutil.disk_usage(path).free


def _device(path):
    path = Path(path)
    while not path.exists() and path != path.parent:
        path = path.parent
    return os.stat(path).st_dev


def _retention_projects(project):
    """This project, then other registered command projects with storage on the same volume."""
    yield project
    registry = getattr(project, 'registry', None)
    if registry is None:
        return
    from .bridge import ProjectBridge
    device = _device(project.results_directory)
    try:
        keys = sorted(registry.read()['projects'])
    except (OSError, ValueError):
        return
    for key in keys:
        if key == getattr(project, 'key', None):
            continue
        try:
            other = ProjectBridge(registry, key)
            if other.supports_action('storage_retention') and _device(other.results_directory) == device:
                yield other
        except (OSError, RuntimeError, ValueError, KeyError):
            continue


def ensure(project, cancelled=lambda: False, *, floor=None, event=lambda message: None):
    """Return None when the floor holds, else apply retention; raise ValueError if space stays short."""
    floor = floor_bytes() if floor is None else floor
    target = project.results_directory
    if floor <= 0 or free_bytes(target) >= floor:
        return None
    tried = []
    for other in _retention_projects(project):
        if cancelled():
            raise ValueError('Project request cancelled.')
        name = other.row.get('name', '') if isinstance(getattr(other, 'row', None), dict) else ''
        if not other.supports_action('storage_retention'):
            continue
        event(f'Free space is under {floor / GB:.0f} GB; applying storage retention to {name or "a project"}.')
        try:
            result = other.call('storage_retention', apply=True, cancelled=cancelled, timeout=3600)
            tried.append(f'{name}: removed {len(result.get("removed", []))}')
        except (OSError, RuntimeError, ValueError) as error:
            tried.append(f'{name}: {error}')
        if free_bytes(target) >= floor:
            return dict(freed_by=tried)
    free = free_bytes(target)
    raise ValueError(
        f'Only {free / GB:.0f} GB is free on the volume that holds this project\'s runs; the floor before a '
        f'source capture is {floor / GB:.0f} GB. Storage retention removed what it safely could ('
        + ('; '.join(tried) or 'nothing applied') + '). Free space with Storage or bulk cleanup, retire runs '
        'you no longer need, or lower admission.min_free_gb in the machine settings.')
