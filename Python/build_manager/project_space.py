# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Where a project's disk space goes: checkout, Git, saved runs, tmp and outside folders.

Headless and read-only: folders are walked without following links and sizes are
allocated bytes, so sparse and cloned files count what they occupy.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

DEPTH = 3          # levels kept below each category for the charts
CHILDREN = 12      # largest entries kept per level; the rest are summed as "Other"

_ROOT = PurePosixPath('/')


@dataclass
class SpaceNode:
    label: str
    path: str = ''
    size: int = 0
    note: str = ''
    children: list = field(default_factory=list)

    def key(self, parent=_ROOT):
        """A unique path-like key for charts that label entries with .name."""
        return parent / self.label.replace('/', '∕')


def allocated(stat):
    blocks = getattr(stat, 'st_blocks', None)
    return blocks * 512 if blocks is not None else stat.st_size


class _Excluded(frozenset):
    """Normalized excluded path strings, passed down the recursion unchanged."""


def measure(path, *, exclude=(), depth=DEPTH, cancelled=lambda: False):
    """SpaceNode for a folder (or file), skipping any path in exclude and never following links."""
    path = Path(path)
    # Compare scandir paths as strings: building a Path per file is the walk's main cost.
    excluded = exclude if isinstance(exclude, _Excluded) else _Excluded(str(Path(item)) for item in exclude)
    node = SpaceNode(path.name or str(path), str(path))
    try:
        stat = path.lstat()
    except OSError:
        return node
    if path.is_symlink() or not path.is_dir():
        node.size = allocated(stat)
        return node
    children = []
    try:
        entries = list(os.scandir(path))
    except OSError:
        return node
    for entry in entries:
        if cancelled():
            break
        if entry.path in excluded:
            continue
        if entry.is_dir(follow_symlinks=False):
            measured = measure(entry.path, exclude=excluded, depth=depth - 1, cancelled=cancelled)
        else:
            try:
                measured = SpaceNode(entry.name, entry.path, allocated(entry.stat(follow_symlinks=False)))
            except OSError:
                continue
        node.size += measured.size
        children.append(measured)
    node.children = trim(children) if depth > 0 else []
    return node


def trim(children):
    children = sorted((child for child in children if child.size > 0), key=lambda child: -child.size)
    if len(children) <= CHILDREN:
        return children
    rest = children[CHILDREN - 1:]
    return children[:CHILDREN - 1] + [SpaceNode(f'{len(rest)} other items', '', sum(child.size for child in rest))]


def category(label, nodes, note=''):
    node = SpaceNode(label, '', sum(child.size for child in nodes), note, trim(nodes))
    return node


def project_space(root, *, run_roots=(), outside=(), cancelled=lambda: False):
    """Space for one project: (project node, outside node).

    run_roots are the project's saved-run folders; outside is a list of
    (label, path, note) the project owns elsewhere, such as its tools cache.
    """
    root = Path(root)
    git = root / '.git'
    tmp = root / 'tmp'
    runs = [Path(folder) for folder in run_roots if Path(folder).is_dir()]
    parts = []
    if git.exists():
        parts.append(category('Git history', measure(git, cancelled=cancelled).children,
                              'Commits, objects and submodules; shrink with git gc, never by deleting'))
    if runs:
        measured = []
        for folder in runs:
            node = measure(folder, cancelled=cancelled)
            node.label = folder.relative_to(root).as_posix() if folder.is_relative_to(root) else str(folder)
            measured.append(node)
        parts.append(category('Saved runs', measured,
                              'Run results, logs and evidence; remove old ones with Clean up…'))
    # Inside tmp, everything that is not a saved-run folder.
    if tmp.is_dir():
        inside = [folder for folder in runs if folder.is_relative_to(tmp)]
        rest = measure(tmp, exclude=inside, cancelled=cancelled)
        if rest.size:
            parts.append(category('Other tmp files', rest.children or [rest],
                                  'Builds, caches and scratch under tmp/'))
    checkout = measure(root, exclude=[git, tmp, *runs], cancelled=cancelled)
    parts.append(category('Checkout files', checkout.children,
                          'Source, assets and local environments such as .venv'))
    project = SpaceNode(root.name, str(root), sum(part.size for part in parts), '', parts)
    elsewhere = []
    for label, path, note in outside:
        if Path(path).exists():
            measured = measure(path, cancelled=cancelled)
            elsewhere.append(SpaceNode(label, str(path), measured.size, note, measured.children))
    return project, SpaceNode('Outside the checkout', '', sum(node.size for node in elsewhere), '', elsewhere)


def shared_locations(home=None):
    """Simulators and emulators every project on this Mac shares: (label, path, note)."""
    home = Path(home or Path.home())
    return [('iOS simulators (shared)', home / 'Library/Developer/CoreSimulator/Devices',
             'Shared by all projects; runs use disposable copies deleted afterwards'),
            ('Android emulators (shared)', home / '.android/avd',
             'Shared by all projects')]


def chart_data(node):
    """(items, nodes, totals, root) for commonUtils Treemap / RadialMap."""
    root = PurePosixPath('/') / node.label.replace('/', '∕')
    nodes, totals = {}, {}

    def walk(current, key):
        totals[key] = current.size
        rows = []
        # Largest first, so charts and lists read the same way.
        for child in sorted(current.children, key=lambda child: -child.size):
            child_key = child.key(key)
            rows.append((child_key, child.size))
            walk(child, child_key)
        if rows:
            nodes[key] = rows
    walk(node, root)
    return nodes.get(root, []), nodes, totals, root
