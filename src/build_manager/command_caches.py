# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Rebuildable caches a command project declares inside its own checkout.

A command project has no adapter to list its storage, so a cache its operations build in the
checkout, such as a game engine's import cache under ``tmp/build``, was invisible to storage
review and bulk cleanup. ``command_caches`` in ``build-project.json`` names them:

``paths``
    Checkout-relative locations. The last component may hold ``*`` and ``?`` wildcards, and
    each match is one cache entry, removed whole.
``keep``
    Optional wildcard patterns for entries that stay, such as the current engine toolchain. An
    entry that a pattern matches, or that could contain a match, is listed but protected.
``operations``
    Optional names of the operations, the test route's included, that use the caches. A run of one holds the
    project's cache slot from its start to its end, so two such runs take turns and cache
    removal waits for neither: it is refused while the slot is held.

Captured source, the results folder and ``.git`` can never be declared.
"""
from fnmatch import fnmatchcase
import os
from pathlib import Path, PurePosixPath
import re
import threading

from .retention import linked, remove_tree, tree_protection_reason

GROUP = 'Project caches'
CATEGORY = 'Rebuildable caches'
LITERAL = re.compile(r'[A-Za-z0-9_.][A-Za-z0-9_. -]*')
PATTERN = re.compile(r'[A-Za-z0-9_.*?][A-Za-z0-9_. *?-]*')
EXAMPLE = ('"command_caches": {"paths": ["tmp/build/Library", "tmp/build/toolchains/*"], '
           '"keep": ["tmp/build/toolchains/current-*"], "operations": ["Build", "Clean"]}')


def resource(descriptor):
    """The host-wide slot that cache writers and cache removal share."""
    return 'project-caches:' + descriptor['project_id']


def _parts(value, *, wildcard_anywhere):
    if (not isinstance(value, str) or not value or '\\' in value or ':' in value
            or PurePosixPath(value).is_absolute()):
        raise ValueError('Command cache paths must be checkout-relative POSIX paths.')
    parts = value.split('/')
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        allowed = PATTERN if (wildcard_anywhere or last) else LITERAL
        if part in {'', '.', '..'} or not allowed.fullmatch(part) or part.endswith((' ', '.')):
            raise ValueError(f'Unsupported command cache path: {value}. Use literal folders, with '
                             'wildcards only in the last component.')
    return parts


def _overlaps(parts, other):
    """Whether one path could be inside the other, comparing wildcard components."""
    return all(fnmatchcase(a, b) or fnmatchcase(b, a) for a, b in zip(parts, other))


def validate(descriptor, operations=None):
    """Check the declaration; ``operations`` are the names a writer may be, by default the commands."""
    policy = descriptor['command_caches']
    if not isinstance(policy, dict) or 'paths' not in policy or set(policy) - {'paths', 'keep', 'operations'}:
        raise ValueError('command_caches needs paths, with optional keep and operations. Example: ' + EXAMPLE)
    paths, keep, writers = policy['paths'], policy.get('keep', []), policy.get('operations', [])
    if not isinstance(paths, list) or not paths or not isinstance(keep, list) or not isinstance(writers, list):
        raise ValueError('command_caches paths, keep and operations must be lists. Example: ' + EXAMPLE)
    operations = list(descriptor['commands']['operations'] if operations is None else operations)
    if any(not isinstance(name, str) or name not in operations for name in writers) or len(set(writers)) != len(writers):
        raise ValueError('command_caches operations must name declared command or test-route operations once each.')
    protected = [name.split('/') for name in descriptor['commands']['source']]
    protected.append(descriptor.get('results', 'test-results/build-manager').split('/'))
    for value in paths:
        parts = _parts(value, wildcard_anywhere=False)
        if parts[0] == '.git' or any(_overlaps(parts, other) for other in protected):
            raise ValueError(f'Command cache {value} overlaps captured source, the results folder or .git.')
    for value in keep:
        _parts(value, wildcard_anywhere=True)


def _kept(parts, keep):
    for pattern in keep:
        other = pattern.split('/')
        if len(other) >= len(parts) and all(fnmatchcase(a, b) for a, b in zip(parts, other)):
            return ('Kept by the project: ' + pattern if len(other) == len(parts)
                    else 'Contains a kept location: ' + pattern)
    return ''


def _plain(root, path):
    for item in (path, *path.parents):
        if item == root:
            return
        if linked(item):
            raise ValueError('Linked cache location: ' + str(path))
    raise ValueError('Cache location escapes the checkout: ' + str(path))


def entries(root, policy):
    """Every current match of the declared paths: {relative name: (path, protection)}."""
    root = Path(root).resolve()
    found = {}
    for value in policy['paths']:
        parts = value.split('/')
        parent = root.joinpath(*parts[:-1])
        try:
            _plain(root, parent)
            children = sorted(os.scandir(parent), key=lambda entry: entry.name) if parent.is_dir() else []
        except (OSError, ValueError):
            continue
        for child in children:
            if not fnmatchcase(child.name, parts[-1]) or child.name.startswith('.') and not parts[-1].startswith('.'):
                continue
            name = '/'.join([*parts[:-1], child.name])
            path = parent / child.name
            reason = _kept(name.split('/'), policy.get('keep', []))
            if not reason and linked(path):
                reason = 'Linked cache location; protected'
            found.setdefault(name, (path, reason))
    return found


def _writer_busy(descriptor):
    """'' when no cache-writing run holds the slot, else why removal must wait."""
    from .resources import HostResourceSlots
    name = resource(descriptor)
    try:
        with HostResourceSlots().acquire({name: 1}, {name: 1}, cancelled=threading.Event(), timeout=0):
            return ''
    except RuntimeError:
        return 'In use by a running operation of this project'


def inventory(project, cancelled):
    policy = project.descriptor['command_caches']
    busy = _writer_busy(project.descriptor) if policy.get('operations') else ''
    rows = []
    for name, (path, reason) in entries(project.root, policy).items():
        if cancelled():
            raise ValueError('Project request cancelled.')
        rows.append(dict(group=GROUP, name=name, path=str(path), category=CATEGORY,
                         protected=' · '.join(filter(None, (reason, busy)))))
    return rows


def delete(project, names, cancelled):
    """Remove reviewed cache entries that still match the declaration, holding the cache slot."""
    if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
        raise ValueError('Select exact Project caches entries from the project inventory.')
    from .resources import HostResourceSlots
    descriptor = project.descriptor
    slot = resource(descriptor)
    removed, skipped = [], []
    try:
        held = HostResourceSlots().acquire({slot: 1}, {slot: 1}, cancelled=threading.Event(), timeout=0)
        held.__enter__()
    except RuntimeError:
        return dict(removed=[], skipped=[f'{name}: In use by a running operation of this project' for name in names])
    try:
        current = entries(project.root, descriptor['command_caches'])
        root = Path(project.root).resolve()
        for name in names:
            if cancelled():
                break
            try:
                if name not in current:
                    raise ValueError('No longer a declared cache entry.')
                path, reason = current[name]
                _plain(root, path)
                reason = reason or (tree_protection_reason(path) if path.is_dir() else '')
                if reason:
                    raise ValueError(reason)
                if path.is_dir():
                    remove_tree(path)
                else:
                    path.unlink()
                removed.append(str(path))
            except (OSError, ValueError) as error:
                skipped.append(f'{name}: {error}')
    finally:
        held.__exit__(None, None, None)
    return dict(removed=removed, skipped=skipped)
