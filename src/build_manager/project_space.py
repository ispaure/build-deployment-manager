# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Where a project's disk space goes: checkout, Git, saved runs, tmp and outside folders.

Headless and read-only: folders are walked without following links and sizes are
allocated bytes, so sparse and cloned files count what they occupy.
"""
import os
from dataclasses import dataclass, field
from functools import partial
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
    warning: str = ''   # one line for the window's summary, such as unowned simulators
    dead: int = 0       # a simulator's dead app copies, already inside size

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
        if callable(path):
            # A location with its own breakdown, such as the simulator ownership groups.
            node = path(cancelled=cancelled)
            if node is not None:
                node.label, node.note = label, node.note or note
                elsewhere.append(node)
        elif Path(path).exists():
            measured = measure(path, cancelled=cancelled)
            elsewhere.append(SpaceNode(label, str(path), measured.size, note, measured.children))
    return project, SpaceNode('Outside the checkout', '', sum(node.size for node in elsewhere), '', elsewhere)


def shared_locations(home=None):
    """Simulators, emulators and caches every project on this Mac shares: (label, path, note).

    path is a folder or file to measure, or a callable returning a SpaceNode.
    Everything here is measured only; nothing offers to delete it.
    """
    from .kept_builds import folder as kept_builds
    from .storage_inventory import storage_index_path
    home = Path(home or Path.home())
    return [('iOS simulators (shared)', partial(simulator_space, home / 'Library/Developer/CoreSimulator/Devices'),
             'Shared by all projects; runs use disposable copies deleted afterwards'),
            ('Android emulators (shared)', home / '.android/avd',
             'Shared by all projects'),
            ('Xcode DerivedData (shared)', home / 'Library/Developer/Xcode/DerivedData',
             'Xcode build products for every project; rebuildable, measured only'),
            ('iOS DeviceSupport (shared)', home / 'Library/Developer/Xcode/iOS DeviceSupport',
             'Symbols Xcode copies from each connected iOS version; measured only'),
            ('Gradle caches (shared)', home / '.gradle',
             'Gradle downloads and build caches for every Android project; measured only'),
            *([('Latest device builds', kept, 'The newest installable build of each app, so it can be sent to another '
                'device after cleanup; a newer build replaces it')] if (kept := kept_builds()) else []),
            ("Manager's storage index", storage_index_path(),
             'The Manager\'s own index of build storage measurements; measured only')]


# Inside a simulator: app copies containermanagerd keeps after an app is reinstalled.
DEAD_APP_COPIES = PurePosixPath('data/Library/Caches/com.apple.containermanagerd/Dead')
UNOWNED = 'Unowned simulators'
RECORDED = 'Recorded by projects'
DEFAULTS = 'Xcode default simulators'
UNOWNED_NOTE = ('Not an Xcode default and not in the Manager\'s simulator ledger: made by hand or by a '
                'project script that bypassed AppleSimulators. The Manager never deletes these; review '
                'them in Xcode › Devices and Simulators.')


def _ledger_records():
    from .simulator_ledger import SimulatorLedger
    try:
        return SimulatorLedger().records(), ''
    except (OSError, ValueError) as error:
        return [], f'The simulator ledger could not be read ({error}); every non-default simulator shows as unowned.'


def _simulator_node(folder, label, info, cancelled):
    dead = folder / DEAD_APP_COPIES
    rest = measure(folder, exclude=[dead], depth=DEPTH - 1, cancelled=cancelled)
    dead_node = measure(dead, depth=1, cancelled=cancelled) if dead.is_dir() else SpaceNode('Dead', str(dead))
    dead_node.label = 'Dead app copies'
    dead_node.note = 'Left behind when apps are reinstalled; erasing the simulator in Xcode reclaims it'
    runtime = str(info.get('runtime', '')).rsplit('.', 1)[-1]
    note = ' · '.join(part for part in (runtime, 'UDID ' + folder.name) if part)
    if dead_node.size:
        from commonUtils.filesystem import format_size
        note += f' · {format_size(dead_node.size)} in dead app copies'
    return SpaceNode(label, str(folder), rest.size + dead_node.size, note,
                     trim([*([dead_node] if dead_node.size else []), *rest.children]), dead=dead_node.size)


def simulator_space(devices_root, *, records=None, cancelled=lambda: False):
    """iOS simulators grouped by owner: unowned, recorded in the ledger, and Xcode defaults.

    Reads CoreSimulator's own device.plist and device_set.plist; never runs
    simctl, boots, erases or deletes anything. records defaults to the Manager's
    simulator ledger. Each simulator's dead app copies are shown as their own child.
    """
    from commonUtils.filesystem import format_size
    from .simulator_ledger import owner_index, owner_label, simulator_devices, xcode_default_udids
    devices_root = Path(devices_root)
    if not devices_root.is_dir():
        return None
    problem = ''
    if records is None:
        records, problem = _ledger_records()
    by_udid, pending = owner_index(records)
    defaults = xcode_default_udids(devices_root)
    groups = {UNOWNED: [], RECORDED: [], DEFAULTS: []}
    folders = []
    for udid, info in simulator_devices(devices_root):
        if cancelled():
            break
        folder = devices_root / udid
        folders.append(folder)
        name = str(info.get('name') or udid)
        owner = by_udid.get(udid) or pending.get(name)
        if owner is not None:
            group, label = RECORDED, f'{name} · {owner_label(owner)}'
        elif udid in defaults:
            group, label = DEFAULTS, name
        else:
            group, label = UNOWNED, name
        groups[group].append(_simulator_node(folder, label, info, cancelled))
    children = []
    for label, nodes in groups.items():
        if not nodes:
            continue
        dead = sum(node.dead for node in nodes)
        note = {UNOWNED: UNOWNED_NOTE, RECORDED: 'Created or adopted through the Manager; listed in its simulator ledger',
                DEFAULTS: 'Created by Xcode for each installed runtime'}[label]
        if dead:
            note = note.rstrip('.') + f'. {format_size(dead)} of this is dead app copies left by reinstalls'
        # Unowned simulators are all listed, never folded into "other items".
        kept = sorted(nodes, key=lambda node: -node.size) if label == UNOWNED else trim(nodes)
        children.append(SpaceNode(label, '', sum(node.size for node in nodes), note, kept))
    other = measure(devices_root, exclude=folders, depth=1, cancelled=cancelled)
    if other.size:
        children.append(SpaceNode('Other simulator files', '', other.size,
                                  'CoreSimulator bookkeeping outside the device folders', trim(other.children)))
    unowned = groups[UNOWNED]
    dead = sum(node.dead for nodes in groups.values() for node in nodes)
    count = sum(len(nodes) for nodes in groups.values())
    summary = [f'{count} simulator' + ('s' if count != 1 else '')]
    if unowned:
        summary.append(f'{len(unowned)} unowned ({format_size(sum(node.size for node in unowned))})')
    if dead:
        summary.append(f'{format_size(dead)} in dead app copies')
    node = SpaceNode('iOS simulators', str(devices_root), sum(child.size for child in children),
                     ' · '.join(summary) + (f'. {problem}' if problem else ''), children)
    if unowned:
        node.warning = f'{len(unowned)} unowned simulator' + ('s' if len(unowned) != 1 else '') + \
            f' ({format_size(sum(child.size for child in unowned))})'
    return node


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
