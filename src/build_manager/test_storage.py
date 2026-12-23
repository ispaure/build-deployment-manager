# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Inventory and explicitly delete evidence from declared project result folders."""
from contextlib import ExitStack
from pathlib import Path, PureWindowsPath
import os
import re
import stat
import time

from commonUtils.runtime.operations import check_cancelled

from .history import load_run
from .locking import workspace_lock
from .retention import linked, nested_clone_reason, nested_workflow_hold_reason, protection_reason, remove_tree

# Copied installers (.apk, .aab, .ipa and zipped .app bundles), logs and media.
BULKY_SUFFIXES = {'.apk', '.aab', '.ipa', '.zip', '.log', '.jsonl', '.stderr',
                  '.png', '.jpg', '.jpeg', '.webp', '.mp4', '.mov'}
LOOSE_SUFFIXES = {'.log', '.jsonl', '.stderr', '.png', '.jpg', '.jpeg', '.webp', '.mp4', '.mov'}
MIN_LOOSE_AGE = 24 * 60 * 60
DEFAULT_RESULTS = 'test-results/build-manager'
MANAGER_ROOT = 'tmp/build-manager'
RUNS = MANAGER_ROOT + '/runs'
TMP_RESULTS = RUNS
# Registrations that chose the tmp layout before tmp/build-manager/ wrote here.
LEGACY_TMP_RESULTS = 'tmp/test-results/build-manager'
RUN_SLUG = re.compile(r'[^a-z0-9]+')
# Command scratch workspaces in the runs folder belong to command storage, not evidence.
PREPARED = re.compile(r'prepared-[a-f0-9]{32}')
STRAY = 'Not a saved run'

README = '''# Checkout scratch space

Everything under `tmp/` is ignored by Git and can be rebuilt or deleted.

| Folder | Owner | Contents |
| --- | --- | --- |
| `tmp/build-manager/runs/` | Build Deployment Manager | One folder per run, named `<UTC date>-<time>-<operation>-<id>`: `plan.json`, `result.json`, step logs, evidence and declared artifacts. `prepared-*` folders are source captures for command projects. |
| `tmp/build/` | Project adapter | Build trees, device workspaces and caches. Rebuilt on demand. |
| `tmp/evidence/<id>/` | People and agents | Test evidence collected outside a Manager run folder. |
| `tmp/scratch/` | People and agents | Throwaway scripts, notes and logs. |

Use the Manager's storage overview to clean runs: it keeps pinned (`.keep`), held
and running work. Older folders such as `tmp/test-results/` stay readable as
history until you remove them.
'''


def evidence_root(project, value):
    if not isinstance(value, str):
        raise ValueError('Test evidence folders must be checkout-relative.')
    path = Path(value)
    windows = PureWindowsPath(value)
    if (not path.parts or path.is_absolute() or windows.drive or windows.root
            or '..' in path.parts or '\x00' in value or '\\' in value or ':' in value):
        raise ValueError('Test evidence folders must be checkout-relative.')
    return project / path


def layout_roots(root, descriptor, layout):
    original = evidence_root(root, descriptor.get('results', DEFAULT_RESULTS))
    if layout is None:
        return (original,)
    temporary, legacy = root / TMP_RESULTS, root / LEGACY_TMP_RESULTS
    if layout == 'tmp':
        ordered = (temporary, original, legacy)
    elif layout == 'descriptor':
        ordered = (original, temporary, legacy)
    else:
        raise ValueError('Unknown registered results layout.')
    return tuple(dict.fromkeys(ordered))


def run_name(operation='', *, now=None):
    """Sortable run folder name: UTC timestamp, operation and a short unique suffix."""
    from datetime import datetime, timezone
    from uuid import uuid4
    stamp = (now or datetime.now(timezone.utc)).strftime('%Y%m%d-%H%M%S')
    slug = RUN_SLUG.sub('-', str(operation or '').lower()).strip('-')[:32].strip('-')
    return '-'.join(part for part in (stamp, slug, uuid4().hex[:8]) if part)


def prepare_writer(root, directory):
    """Validate and create a run writer; describe the Manager folder on first use."""
    root, directory = Path(root), Path(directory)
    checked_writer(root, directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    manager = root / MANAGER_ROOT
    if directory.is_relative_to(manager):
        readme = manager / 'README.md'
        if not readme.exists() and not linked(readme):
            try:
                readme.write_text(README, encoding='utf-8')
            except OSError:
                pass  # The map is a convenience; never block a run on it.
    return checked_writer(root, directory)


def checked_writer(root, directory):
    if (not directory.is_relative_to(root) or directory == root or '..' in directory.parts
            or any(linked(part) for part in (directory, *directory.parents))
            or root not in directory.resolve().parents):
        raise ValueError('Result storage must remain inside the project checkout without links.')
    if any(part.exists() and not part.is_dir() for part in (directory, *directory.parents)):
        raise ValueError('Result storage requires a directory.')
    return directory


def check_storage_registration(project):
    if hasattr(project, 'registry'):
        original = getattr(project, 'row', {})
        layout = original.get('results_layout')
        row, descriptor = project.registry.resolve(project.key, trusted=True, storage=layout is not None)
        if (row['root'] != str(project.root) or descriptor != project.descriptor
                or row.get('results_layout') != layout
                or layout is not None and row['descriptor'] != original['descriptor']):
            raise ValueError('Project registration changed. Reopen the project to use its current storage settings.')
        return row, descriptor


def history_roots(project):
    primary = Path(project.results_directory).absolute()
    root = Path(getattr(project, 'root', primary.parent)).absolute()
    declared = getattr(project, 'descriptor', {}).get('legacy_results', [])
    roots = (primary, *getattr(project, 'other_results_directories', ()),
             *(evidence_root(root, value) for value in declared))
    return tuple(dict.fromkeys(folder for folder in roots if folder != root
                              and folder.is_relative_to(root) and '..' not in folder.parts
                              and not any(linked(part) for part in (folder, *folder.parents))))


def result_roots(project):
    directory = getattr(project, 'results_directory', None)
    if directory is None:
        return {}
    primary = Path(directory).absolute()
    root = Path(getattr(project, 'root', primary.parent)).absolute()
    declared = getattr(project, 'descriptor', {}).get('test_evidence', [])
    extras = [evidence_root(root, value) for value in declared]
    return {folder: folder in extras for folder in (*history_roots(project), *extras)
            if folder != root and folder.is_relative_to(root)
            and '..' not in folder.parts
            and not any(linked(part) for part in (folder, *folder.parents))}


def run_directories(project):
    """Folders whose direct children are saved runs, for History, Home and Storage.

    Result folders hold runs directly. Declared evidence folders hold runs
    directly or one topic folder down, for example
    ``tmp/test-results/<topic>/<run>`` written by ``run --output``. Discovery
    never goes deeper and never follows links.
    """
    roots = result_roots(project)
    folders = list(history_roots(project))
    for root, loose in roots.items():
        if not loose:
            continue
        folders.append(root)
        try:
            children = sorted(root.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if (child.name.startswith('.') or child in roots or linked(child) or not child.is_dir()
                        or is_run(child, True)):
                    continue
            except OSError:
                continue
            folders.append(child)
    return tuple(dict.fromkeys(folders))


def run_listing(project):
    """Arguments for :func:`history.recent_runs` covering every saved-run folder."""
    folders = run_directories(project)
    results = set(history_roots(project))
    return (folders[0] if folders else None, folders[1:],
            tuple(folder for folder in folders if folder not in results))


def is_run(path, loose=False):
    """A saved Manager run; in evidence folders it also needs the Manager's plan record."""
    return (path / 'result.json').is_file() and (not loose or (path / 'plan.json').is_file())


def nested_run_parent(project, path, roots=None):
    """True for a run inside a topic folder directly inside a declared evidence folder."""
    roots = result_roots(project) if roots is None else roots
    topic = Path(path).parent
    return (topic.parent in roots and roots[topic.parent] and topic not in roots
            and not topic.name.startswith('.') and not linked(topic))


def stray_folder(project, path, roots=None):
    """A folder that something else wrote straight into the Manager-owned runs folder.

    tmp/build-manager/runs/ holds only saved runs and command workspaces, so any other
    folder there, such as a copied installer, is loose evidence: it is removed whole
    once idle, as an unstructured evidence folder is. Other result folders may be
    shared with project tools and list only their runs.
    """
    roots = result_roots(project) if roots is None else roots
    path = Path(path)
    manager_runs = (Path(getattr(project, 'root', '.')).absolute() / RUNS)
    return (path.parent == manager_runs and roots.get(path.parent) is False and not path.name.startswith('.')
            and not PREPARED.fullmatch(path.name) and not linked(path) and path.is_dir()
            and not (path / 'result.json').exists())


def size(info):
    return getattr(info, 'st_blocks', (info.st_size + 511) // 512) * 512


def stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def fail(error):
    raise error


def run_files(path, *, cancelled=lambda: False):
    """Return ordinary files within a run. Refuse embedded checkouts.

    A nested dependency clone whose commits all exist on its remote is part of a
    copied build tree, not a checkout; see retention.nested_clone_reason.
    """
    for directory, dirs, files in os.walk(path, onerror=fail):
        check_cancelled(cancelled)
        folder = Path(directory)
        if '.git' in dirs or '.git' in files:
            if folder == Path(path):
                raise ValueError('Contains a source checkout')
            if reason := nested_clone_reason(folder / '.git'):
                raise ValueError(reason)
        dirs[:] = [name for name in dirs if not linked(folder / name)]
        for name in files:
            check_cancelled(cancelled)
            file = os.path.join(directory, name)
            info = os.lstat(file)
            # A regular file by lstat is never a symlink; junctions exist only on
            # Windows. Skipping the extra link checks halves the cost per file.
            if stat.S_ISREG(info.st_mode) and (os.name != 'nt' or not linked(Path(file))):
                yield Path(file), info


def run_state(path):
    records = [path / name for name in ('plan.json', 'result.json')]
    if any(linked(record) or not record.is_file() for record in records):
        raise ValueError('Run record is missing or linked')
    _, report = load_run(records[1])
    status = report['status']
    reason = ''
    if status in {'queued', 'running'}:
        reason = 'Run is active'
    elif status == 'unknown' or any(row['status'] == 'unknown' for row in report['phases']):
        reason = 'External outcome needs review'
    elif report.get('holds') or status == 'awaiting_review' and not report.get('retirement'):
        reason = 'Run is saved for review or continuation'
    else:
        reason = protection_reason(path) or nested_workflow_hold_reason(path)
    return status, reason, [stamp(record.lstat()) for record in records]


def inspect(path, kind, *, cancelled=lambda: False):
    check_cancelled(cancelled)
    info = path.lstat()
    if linked(path):
        raise ValueError('Linked evidence')
    if kind == 'file':
        if not stat.S_ISREG(info.st_mode) or path.suffix.lower() not in LOOSE_SUFFIXES:
            raise ValueError('File is outside the declared evidence types')
        reason = ''
        if (path.parent / '.keep').exists() or path.with_name(path.name + '.keep').exists():
            reason = 'Pinned by .keep'
        elif time.time() - info.st_mtime < MIN_LOOSE_AGE:
            reason = 'Recently written'
        return dict(status='Loose evidence', protected=reason, allocated_bytes=size(info), bulky_bytes=size(info),
                    version=stamp(info))
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('Run folder is missing')
    if kind == 'folder':
        reason, total, version, logical = inspect_folder(path, info, cancelled=cancelled)
        status, bulky = 'Evidence folder', total
        if not reason and any(os.path.lexists(path / name) for name in ('supervisor.lock', 'plan.json')):
            # A run creates both before it writes result.json.
            reason = 'Run is starting or its records are incomplete'
    else:
        status, reason, version = run_state(path)
        total = bulky = 0
        logical = 0 if hasattr(info, 'st_blocks') else None
        for file, file_info in run_files(path, cancelled=cancelled):
            total += size(file_info)
            if file.suffix.lower() in BULKY_SUFFIXES:
                bulky += size(file_info)
            if logical is not None:
                logical = logical + file_info.st_size if file_info.st_dev == info.st_dev else None
    return dict(status=status, protected=reason, allocated_bytes=total, bulky_bytes=bulky, version=version,
                logical_bytes=logical, measurement_identity=stamp(info))


def inspect_folder(path, info, *, cancelled):
    """Unstructured evidence folders are disposable as a whole once idle and unprotected.

    Nested Manager runs keep their own protections: an active, held or unknown
    outcome anywhere inside protects the whole folder.
    """
    reason = protection_reason(path) or nested_workflow_hold_reason(path)
    total = 0
    logical = 0 if hasattr(info, 'st_blocks') else None
    newest = None
    for file, file_info in run_files(path, cancelled=cancelled):
        total += size(file_info)
        if logical is not None:
            logical = logical + file_info.st_size if file_info.st_dev == info.st_dev else None
        newest = max(newest or 0, file_info.st_mtime)
        if not reason and file.name == 'result.json' and (file.parent / 'plan.json').is_file():
            try:
                reason = run_state(file.parent)[1]
            except (OSError, ValueError, KeyError) as error:
                reason = 'Nested run is unreadable: ' + str(error)
            if reason:
                reason = 'Nested run ' + file.parent.name + ': ' + reason
    newest = info.st_mtime if newest is None else newest
    if not reason and time.time() - newest < MIN_LOOSE_AGE:
        reason = 'Recently written'
    return reason, total, stamp(info) + [newest], logical


def _inventory_row(path, kind, cancelled):
    try:
        row = inspect(path, kind, cancelled=cancelled)
    except (OSError, ValueError, KeyError) as error:
        row = dict(status='Unavailable', protected=str(error), allocated_bytes=None, bulky_bytes=None, version=None)
    version = row['version']
    modified = (version[1][-1] / 1e9 if kind == 'run' else version[-1] if kind == 'folder'
                else version[-1] / 1e9) if version else None
    return dict(row, path=str(path), name=path.name, kind=kind, modified=modified)


def inventory(project, *, cancelled=lambda: False):
    rows = []
    roots = result_roots(project)
    for folder, loose in roots.items():
        check_cancelled(cancelled)
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            check_cancelled(cancelled)
            if path.name.startswith('.') or linked(path) or path in roots:
                continue
            kind = 'run' if is_run(path, loose) else 'folder' if path.is_dir() else 'file'
            stray = kind == 'folder' and not loose and stray_folder(project, path, roots)
            if kind == 'folder' and not loose and not stray:
                continue
            if kind == 'file' and (not loose or path.suffix.lower() not in LOOSE_SUFFIXES or not path.is_file()):
                continue
            row = _inventory_row(path, kind, cancelled)
            if stray:
                row['status'] = STRAY
            rows.append(row)
            if kind == 'folder' and not stray:
                rows.extend(_nested_runs(path, cancelled))
    return rows


def _nested_runs(folder, cancelled):
    """Runs saved one level inside an evidence topic folder, listed as runs of their own."""
    rows = []
    try:
        children = sorted(folder.iterdir())
    except OSError:
        return rows
    for path in children:
        check_cancelled(cancelled)
        if path.name.startswith('.') or linked(path) or not is_run(path, True):
            continue
        row = _inventory_row(path, 'run', cancelled)
        rows.append(dict(row, name=folder.name + '/' + path.name))
    return rows


def delete(project, rows, *, entire=False):
    check_storage_registration(project)
    result = dict(removed=[], skipped=[])
    roots = result_roots(project)
    for row in rows:
        path = Path(row['path'])
        kind = row['kind']
        try:
            nested = kind == 'run' and nested_run_parent(project, path, roots)
            stray = kind == 'folder' and path.parent in roots and stray_folder(project, path, roots)
            if ((path.parent not in roots and not nested) or path in roots or path.name.startswith('.')
                    or kind not in {'run', 'file', 'folder'}
                    or kind == 'file' and not roots[path.parent]
                    or kind == 'folder' and not roots[path.parent] and not stray):
                raise ValueError('Select a direct entry in a declared evidence folder')
            with ExitStack() as locks:
                if any(linked(part) for part in (path, *path.parents)):
                    raise ValueError('Linked evidence')
                if kind == 'folder':
                    locks.enter_context(workspace_lock(path.parent / ('.' + path.name + '.retention.lock')))
                if kind == 'run':
                    if not path.is_dir() or linked(path / 'supervisor.lock'):
                        raise ValueError('Run folder or lock is unavailable')
                    locks.enter_context(workspace_lock(path / 'supervisor.lock'))
                    locks.enter_context(workspace_lock(path.parent / ('.' + path.name + '.retention.lock')))
                current = inspect(path, kind)
                size_key = 'allocated_bytes' if entire else 'bulky_bytes'
                if current['protected'] or current['version'] != row['version'] or current[size_key] != row[size_key]:
                    raise ValueError(current['protected'] or 'Evidence changed. Refresh and review the selection again')
                if kind == 'folder':
                    remove_tree(path)
                elif kind == 'file':
                    if entire:
                        raise ValueError('Loose evidence uses Delete bulky files')
                    path.unlink()
                elif entire:
                    # Keep the supervisor lock in place for concurrent resume attempts and Windows.
                    # Keep the history records until bulky data has been removed.
                    for child in path.iterdir():
                        if child.name not in {'supervisor.lock', 'plan.json', 'result.json'}:
                            remove_tree(child)
                    (path / 'result.json').unlink()
                    (path / 'plan.json').unlink()
                else:
                    for file, _ in run_files(path):
                        if file.suffix.lower() in BULKY_SUFFIXES:
                            file.unlink()
            result['removed'].append(str(path))
        except (OSError, RuntimeError, ValueError) as error:
            result['skipped'].append(str(path) + ': ' + str(error))
    return result
