# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Retention of project-declared scratch created in a fresh command workspace."""
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import operator
import os
from pathlib import Path
import re
import stat
import time


from .history import MAX_RESULT_BYTES, load_run
from .locking import WorkspaceBusy, operation_lock_path, workspace_lock
from .profiles import save_json
from .digests import digest_scope, file_digest
from .retained_evidence import passed_phase_rows, select_artifact, verify_artifact
from .retention import allocated_bytes, beyond_keep, linked, nested_clone_reason, remove_tree, tree_protection_reason
from .test_storage import BULKY_SUFFIXES

WORKSPACE = re.compile(r'prepared-[a-f0-9]{32}')
# Dot folders (Gradle's .gradle, CMake's .cxx) are allowed; '.', '..' and .git never are.
COMPONENT = re.compile(r'[A-Za-z0-9_.][A-Za-z0-9_. -]*')
GROUP = 'Command scratch'


class ProtectedRun(ValueError):
    """The saved workflow still needs its data."""


def validate_policy(policy, operations, tests=()):
    """Check a ``command_storage`` policy against the command ``operations``.

    ``generated`` may be left out, or name the test route's operations (``tests``): a project
    whose runs are only test-route captures still gets its workspaces retired by the limits.
    """
    limits = {'keep', 'age_days', 'keep_completed', 'max_completed_bytes'}
    if not isinstance(policy, dict) or set(policy) - {'generated'} - limits:
        raise ValueError('Command storage requires generated paths by operation.')
    if 'max_completed_bytes' in policy and 'keep_completed' not in policy:
        raise ValueError('A completed payload budget requires a completed run count.')
    if policy.get('keep_completed') == 0:
        raise ValueError('Keep at least one completed run per operation.')
    for key in limits & policy.keys():
        if key in policy and (type(policy[key]) is not int or policy[key] < 0):
            raise ValueError(f'Command storage {key} must be a nonnegative integer.')
    groups = policy.get('generated', {})
    if not isinstance(groups, dict) or groups.keys() - operations.keys() - set(tests):
        raise ValueError('Declare generated directories for named command or test route operations.')
    if not groups and not limits & policy.keys():
        raise ValueError('Command storage needs generated directories or a retention limit.')
    for operation, patterns in groups.items():
        steps = operations.get(operation, ())
        if any(step['effect'] == 'build' for step in steps) and not any(step.get('artifacts') for step in steps):
            raise ValueError('Declare a retained build product before enrolling build scratch.')
        if not isinstance(patterns, list) or not patterns:
            raise ValueError('List the generated directories relative to the prepared workspace.')
        for pattern in patterns:
            if not isinstance(pattern, str):
                raise ValueError('Generated paths must be relative directory names.')
            parts = pattern.split('/')
            leaf = parts[-1].removesuffix('*')
            if any(p.casefold() == '.git' for p in parts):
                raise ValueError(f'Generated path {pattern} reaches into .git, which is never generated scratch.')
            if not all(COMPONENT.fullmatch(p) and not p.endswith((' ', '.')) for p in [*parts[:-1], leaf]):
                raise ValueError(f'Unsupported generated path {pattern}. Use literal workspace directories with at '
                                 'most a final name prefix and *; names may start with a dot, but cannot be '
                                 '"." or "..", end with a dot or space, or hold other punctuation.')
            if (parts[0].casefold() == 'artifacts' or len(parts) == 1 and
                    any(_matches(name, pattern.casefold()) for name in ('source', 'artifacts'))):
                raise ValueError('Captured source and artifact roots are protected.')


def _matches(name, pattern):
    return name.startswith(pattern[:-1]) if pattern.endswith('*') else name == pattern


def _plain(path):
    if not path.is_absolute() or path != path.resolve() or any(linked(p) for p in (path, *path.parents)):
        raise ValueError('Linked or noncanonical storage path: ' + str(path))
    return path


def _id(path):
    info = path.stat()
    if not info.st_ino:
        raise ValueError('Storage directory identity is unavailable.')
    return [info.st_dev, info.st_ino]


def _same_id(recorded, current):
    """Whether a recorded [device, inode] still names this directory.

    A replaced directory gets a new inode. The device number alone is not stable:
    macOS can renumber a volume across restarts, which must not orphan every
    earlier receipt. Callers always pair this with the recorded path.
    """
    return recorded == current or (
        isinstance(recorded, list) and isinstance(current, list) and len(recorded) == len(current) == 2
        and type(recorded[1]) is int and recorded[1] == current[1])


def _inner_link(workspace, path):
    """True when a declared path crosses a link that resolves back inside its workspace.

    Such a link is project layout, such as build -> tmp/build: it is never followed
    or removed, and its destination is covered only by its own declaration. A link
    that leaves the workspace still refuses the whole workspace.
    """
    for part in (*reversed(path.relative_to(workspace).parents[:-1]), path.relative_to(workspace)):
        current = workspace / part
        if linked(current):
            try:
                target = current.resolve(strict=True)
            except (OSError, RuntimeError):
                return False
            return target != workspace and target.is_relative_to(workspace.resolve())
    return False


def _receipt(workspace):
    return workspace.parent / ('.' + workspace.name + '.command-storage.json')


def _targets(workspace, patterns):
    """Inspect only the named directories or immediate siblings under a declared prefix."""
    found = {}
    for pattern in patterns:
        path = workspace / pattern
        if _inner_link(workspace, path.parent if pattern.endswith('*') else path):
            continue
        parent = _plain(path.parent)
        if not parent.exists():
            continue
        paths = (p for p in parent.iterdir() if _matches(p.name, path.name)) if pattern.endswith('*') else [path]
        for target in paths:
            if _inner_link(workspace, target):
                continue
            _plain(target)
            if target.exists():
                if not target.is_dir():
                    raise ValueError('Generated output is not a directory: ' + str(target))
                found[target.relative_to(workspace).as_posix()] = _id(target)
    if any(parent.as_posix() in found for name in found for parent in Path(name).parents):
        raise ValueError('Generated directory declarations overlap.')
    return found


def _lease_path(path):
    return _plain(path.parent / ('.' + path.name + '.retention.lock'))


def _patterns(project, receipt):
    """Declared scratch for the operations this workspace built (a journey can build several)."""
    generated = project.descriptor['command_storage'].get('generated', {})
    operations = receipt.get('operations') or [receipt['operation']]
    return list(dict.fromkeys(pattern for operation in operations for pattern in generated.get(operation, [])))


def _built_operations(project, plan):
    """A delivery journey names its build operations through its declared destinations."""
    if plan.operation in project.descriptor['command_storage'].get('generated', {}) or not plan.journey:
        return [plan.operation]
    declared = project.descriptor.get('journey', {}).get('destinations', {})
    return list(dict.fromkeys(declared[name]['build'] for name in plan.journey.get('destinations', {})
                              if name in declared))


def _identity(plan, workspace):
    return dict(schema=1, workspace=str(workspace), directory_id=_id(workspace),
                adapter=plan.adapter, operation=plan.operation, plan_identity=plan.identity)


def check_fresh_scope(workspace, policy, operation):
    """Refuse a capture that already holds generated scratch of any operation.

    Every operation's declarations count: an iOS capture that copied a stale Android build
    tree holds that scratch too, and it would be copied into every later workspace.
    """
    generated = policy.get('generated', {})
    patterns = list(dict.fromkeys([*generated.get(operation, []),
                                   *(pattern for rows in generated.values() for pattern in rows)]))
    found = _targets(workspace, patterns)
    if found:
        raise ValueError('Declared generated directory already exists in captured source: '
                         + ', '.join(sorted(found)) + '. Remove it from the checkout, or let Git ignore it, '
                         'which the capture then skips.')


def record_preparation(project, plan):
    workspace = _plain(Path(plan.workspace))
    if workspace.parent != project.results_directory or not WORKSPACE.fullmatch(workspace.name):
        raise ValueError('Expected a fresh Manager command workspace.')
    path = _plain(_receipt(workspace))
    if path.exists():
        raise ValueError('Command workspace already has a storage receipt.')
    from .workflows import started_identities
    save_json(path, dict(_identity(plan, workspace), started_identities=started_identities(plan)))


def _prepared_as(plan, receipt):
    """Whether ``plan`` is the plan this workspace was prepared for, or the same plan as it started.

    The GUI and the CLI apply the start-review policy (and may authorize deliveries) after the
    adapter prepared the plan, which changes its identity. Receipts list those identities; for
    older ones, a plan the transforms could have started from must hash to the recorded identity.
    """
    if plan.identity == receipt['plan_identity'] or plan.identity in receipt.get('started_identities', ()):
        return True
    if 'started_identities' in receipt:
        return False
    from .workflows import unstarted_candidates
    return any(candidate.identity == receipt['plan_identity'] for candidate in unstarted_candidates(plan))


def _read(project, workspace):
    _plain(workspace)
    path = _plain(_receipt(workspace))
    if not path.is_file() or path.stat().st_size > 262144:
        raise ValueError('No valid preparation receipt. Review this workspace manually.')
    with path.open('rb') as stream:
        try:
            receipt = json.loads(stream.read(262145))
        except RecursionError as error:
            raise ValueError('Invalid command storage receipt.') from error
    if (not isinstance(receipt, dict) or receipt.get('schema') != 1
            or receipt.get('workspace') != str(workspace) or not _same_id(receipt.get('directory_id'), _id(workspace))
            or not isinstance(receipt.get('adapter'), dict)
            or receipt['adapter'].get('checkout') != str(project.root)
            or receipt['adapter'].get('project_id') != project.descriptor['project_id']
            or not isinstance(receipt.get('operation'), str)
            or not isinstance(receipt.get('plan_identity'), str)
            or not isinstance(receipt.get('started_identities', []), list) or len(receipt.get('started_identities', [])) > 4
            or any(not isinstance(value, str) for value in receipt.get('started_identities', []))):
        raise ValueError('Foreign or changed workspace ownership.')
    completed = {'output', 'output_id', 'directories', 'used_ns'}
    if completed.intersection(receipt) and (
            not isinstance(receipt.get('output'), str) or not isinstance(receipt.get('output_id'), list)
            or not isinstance(receipt.get('directories'), dict) or type(receipt.get('used_ns')) is not int):
        raise ValueError('Incomplete command storage receipt.')
    if 'payload_ids' in receipt and not isinstance(receipt['payload_ids'], dict):
        raise ValueError('Invalid command payload ownership.')
    if 'payload_bytes' in receipt and (type(receipt['payload_bytes']) is not int or receipt['payload_bytes'] < 0):
        raise ValueError('Invalid command payload size.')
    return receipt


@contextmanager
def _saved_run(project, workspace, output, identity, *, discard_payload=False):
    """Use executor lock order, then bind the saved result and plan to the original preparation."""
    _plain(output)
    if (project.root not in output.parents or output == workspace or output in workspace.parents
            or workspace in output.parents or not output.is_dir()):
        raise ValueError('Run output must be separate from its workspace inside the originating checkout.')
    with ExitStack() as locks:
        for lock in (output / 'supervisor.lock', output.parent / ('.' + output.name + '.retention.lock'),
                     workspace.parent / ('.' + workspace.name + '.retention.lock'), operation_lock_path(workspace)):
            if not _plain(lock).is_file():
                raise ValueError('Saved run is missing an executor lock file.')
            locks.enter_context(workspace_lock(lock))
        receipt = _read(project, workspace)
        for name in ('result.json', 'plan.json'):
            path = _plain(output / name)
            if not path.is_file() or path.stat().st_size > MAX_RESULT_BYTES:
                raise ValueError('Run evidence is missing or too large.')
        plan, report = load_run(output / 'result.json')
        accepted = {receipt['plan_identity'], *receipt.get('started_identities', ())}
        if (plan.workspace != str(workspace) or identity not in accepted and identity != plan.identity
                or not _prepared_as(plan, receipt) or
                any(not (_same_id if key == 'directory_id' else operator.eq)(receipt.get(key), value)
                    for key, value in _identity(plan, workspace).items() if key != 'plan_identity')):
            raise ValueError('Saved plan and workspace preparation identity disagree.')
        if (report.get('source') != plan.source or report.get('project') != plan.project
                or report.get('operation') != plan.operation):
            raise ValueError('Saved result differs from the prepared project or source.')
        if report['status'] != 'passed' or report.get('holds'):
            raise ProtectedRun('Run is incomplete or held for continuation.')
        rows = passed_phase_rows(report, [phase.id for phase in plan.phases])
        for path in (output, workspace):
            reason = tree_protection_reason(path)
            if reason:
                raise ProtectedRun(reason)
        expected_originals, expected_copies = set(), set()
        # Test route reports: a route Test plan writes to reports/, build gates to test-route-<id>/reports/.
        report_folders = {workspace / 'reports', *(path / 'reports' for path in workspace.glob('test-route-*'))}
        # Delivery journeys record each install or upload in receipts/, beside the packages.
        evidence_folders = report_folders | {workspace / 'receipts'}
        for phase in plan.phases:
            row = rows[phase.id]
            if len(row.get('artifacts', [])) != len(phase.artifacts):
                raise ValueError('Saved artifact inventory differs from the plan.')
            for artifact in phase.artifacts:
                original = _plain(Path(artifact))
                evidence = original.parent in evidence_folders and phase.kind != 'build'
                if not evidence and workspace / 'artifacts' not in original.parents:
                    raise ValueError('Package lies outside the prepared artifact directory.')
                copy = select_artifact(row, original, copied_under=output / 'artifacts')
                _plain(Path(copy['path']))
                if discard_payload:
                    expected_originals.add(original)
                    expected_copies.add(Path(copy['path']))
                else:
                    _verify_retained(copy)
        if discard_payload:
            # The run's own index of its artifacts is part of the saved run, not a foreign file.
            from .run_recording import ARTIFACT_INDEX
            expected_copies.add(output / 'artifacts' / ARTIFACT_INDEX)
            for folder, expected in zip(_payload_paths(workspace, output)[1:], (expected_originals, expected_copies)):
                _plain(folder)
                if folder.exists() and _unexpected(folder, expected):
                    raise ProtectedRun('Artifact folder contains files outside the saved run inventory.')
        yield receipt


def _unexpected(folder, expected):
    """Entries under ``folder`` that are neither an expected file nor a folder leading to one.

    Packages may sit in subfolders (``artifacts/development/App.ipa``), so the whole tree is
    compared, not only its top level. Links are never followed.
    """
    allowed = set(expected)
    for path in expected:
        allowed.update(parent for parent in path.parents if folder in parent.parents)
    found = []
    for base, folders, files in os.walk(folder, followlinks=False):
        found.extend(Path(base) / name for name in (*folders, *files))
    return [path for path in found if path not in allowed and not _hold_sidecar(path, allowed)]


_HOLD_SIDECARS = ('.manager-holds.json', '.manager-holds.lock')


def _hold_sidecar(path, allowed):
    """The Manager's own hold record (or its lock) for an expected entry beside it.

    A device install or paused workflow holds a package folder through
    ``.<name>.manager-holds.json``; releasing the hold leaves the record behind with no
    lease. The caller has already refused any tree with a live hold, so a leftover
    record must not keep the payload for good. A record for anything else still counts.
    """
    name = path.name
    suffix = next((end for end in _HOLD_SIDECARS if name.endswith(end)), None)
    if suffix is None or not name.startswith('.') or path.is_symlink() or not path.is_file():
        return False
    return path.parent / name[1:-len(suffix)] in allowed


def _verify_retained(copy):
    """Check a retained package, accepting one the saved run's bulky-file cleanup removed.

    Delete bulky files keeps a run's records and drops its packages. Without this, the
    rebuildable scratch of every such run would stay protected for good. A copy that is
    present must still match, and so must the workspace original while it remains.
    """
    path = Path(copy['path'])
    if os.path.lexists(path) or path.suffix.lower() not in BULKY_SUFFIXES:
        return verify_artifact(copy, file_digest)
    original = Path(copy.get('original_path', copy['path']))
    if original != path and os.path.lexists(original):
        verify_artifact(dict(copy, path=str(original)), file_digest, verify_original=False)


def _workspaces(directory):
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if WORKSPACE.fullmatch(path.name) and not linked(path) and path.is_dir():
                yield path


def _cutoff(policy):
    return time.time_ns() - policy.get('age_days', 1) * 86400_000_000_000


def _candidates(project, directory):
    """Rank completed workspaces independently for each declared operation."""
    return _ranked(project, directory)[0]


def _ranked(project, directory):
    """(candidates, capped): capped ones are due only because a busy day passed the limit."""
    groups = defaultdict(list)
    policy = project.descriptor['command_storage']
    for path in _workspaces(directory):
        try:
            receipt = _read(project, path)
            if receipt.get('directories'):
                groups[receipt['operation']].append(path)
        except (OSError, ValueError):
            continue
    cutoff_ns = _cutoff(policy)
    keep = policy.get('keep', 3)
    candidates, capped = set(), set()
    for entries in groups.values():
        older = beyond_keep(entries, keep=keep, last_used=lambda p: p.stat().st_mtime_ns)
        for index, path in enumerate(older, keep):
            if path.stat().st_mtime_ns <= cutoff_ns:
                candidates.add(path)
            elif keep and index >= recent_limit(keep):
                # Within the age window, a busy day still keeps only twice the count.
                candidates.add(path)
                capped.add(path)
    return candidates, capped


def recent_limit(keep):
    """How many workspaces of one operation the age window can keep: a day can make dozens."""
    return 2 * keep


# An unfinished preparation may still be waiting in Review plan or starting its run.
UNFINISHED_GRACE_DAYS = 1
# Past this, the count no longer keeps one: a plan nobody ran in days is abandoned. A
# saved run that is open, held or unreadable still keeps its workspace.
UNFINISHED_STALE_DAYS = 3
_OPEN_STATUSES = {'queued', 'running', 'awaiting_review', 'unknown'}


def _retention_lock(workspace):
    return workspace.parent / ('.' + workspace.name + '.retention.lock')


def _last_activity_ns(workspace):
    times = [workspace.stat().st_mtime_ns]
    for path in (_receipt(workspace), operation_lock_path(workspace), _retention_lock(workspace)):
        try:
            times.append(path.lstat().st_mtime_ns)
        except FileNotFoundError:
            pass
    return max(times)


def _unfinished(project, directory):
    """Workspaces with no enrolled successful run, and those due for removal.

    Returns ({workspace: receipt or None}, due). A workspace without any receipt was
    prepared before command storage existed; a damaged receipt is never listed here.
    Each operation keeps its newest count, and nothing younger than the policy age
    or the unfinished grace period is due. The count keeps nothing idle for longer than
    UNFINISHED_STALE_DAYS. The grace is for a plan that may still start: a workspace whose
    runs all ended (failed, cancelled or retired, none held) is due as soon as the count
    no longer keeps it.
    """
    found, groups = {}, defaultdict(list)
    for path in _workspaces(directory):
        receipt_path = _receipt(path)
        try:
            receipt = _read(project, path)
        except ValueError:
            if os.path.lexists(receipt_path):
                continue
            receipt = None
        except OSError:
            continue
        else:
            if receipt.get('output'):
                continue
        found[path] = receipt
        groups[receipt['operation'] if receipt else None].append(path)
    policy = project.descriptor['command_storage']
    days = max(policy.get('age_days', 1), UNFINISHED_GRACE_DAYS)
    cutoff_ns = time.time_ns() - days * 86400_000_000_000
    stale_ns = time.time_ns() - max(days, UNFINISHED_STALE_DAYS) * 86400_000_000_000
    due = set()
    runs = _runs_using(project, found)
    ended = {path for path, rows in runs.items()
             if rows and all(report is not None and not report.get('holds')
                             and (report['status'] not in _OPEN_STATUSES or report.get('retirement'))
                             for _, report in rows)}
    for entries in groups.values():
        older = beyond_keep(entries, keep=policy.get('keep', 3), last_used=_last_activity_ns)
        due.update(path for path in older if _last_activity_ns(path) <= cutoff_ns or path in ended)
        due.update(path for path in entries if _last_activity_ns(path) <= stale_ns)
    return found, due


def _runs_using(project, workspaces):
    """Saved runs whose plan names one of these workspaces: {workspace: [(run, report or None)]}."""
    from .test_storage import run_directories
    wanted = {str(path): path for path in workspaces}
    found = defaultdict(list)
    if not wanted:
        return found
    for folder in run_directories(project):
        try:
            children = sorted(folder.iterdir())
        except OSError:
            continue
        for run in children:
            if WORKSPACE.fullmatch(run.name) or run.name.startswith('.') or linked(run) or not run.is_dir():
                continue
            plan = run / 'plan.json'
            try:
                if linked(plan) or not plan.is_file() or plan.stat().st_size > MAX_RESULT_BYTES:
                    continue
                workspace = json.loads(plan.read_text(encoding='utf-8')).get('workspace')
            except (OSError, ValueError, AttributeError, RecursionError):
                continue
            if workspace not in wanted:
                continue
            try:
                _, report = load_run(run / 'result.json')
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                report = None
            found[wanted[workspace]].append((run, report))
    return found


def _run_need(workspace, runs):
    """Why a saved run still needs this workspace, or ''."""
    for run, report in runs.get(workspace, ()):
        if report is None:
            return f'Saved run {run.name} uses this workspace but cannot be read.'
        if report.get('retirement') and not report.get('holds'):
            continue  # Retired: it can never continue, and its record and copied artifacts stay.
        if report['status'] in _OPEN_STATUSES or report.get('holds'):
            return f'Saved run {run.name} still needs this workspace.'
    return ''


def _unfinished_reason(project, workspace, receipt, due, runs, *, deep=True):
    """Why an unfinished workspace must stay, or '' when it may be removed."""
    if workspace not in due:
        return ('Recent or newest unfinished preparation; kept by count or age.' if receipt else
                'Recent or newest preparation without a storage receipt; kept by count or age.')
    if reason := _run_need(workspace, runs):
        return reason
    for lock in (operation_lock_path(workspace), _retention_lock(workspace)):
        if lock.is_file():
            try:
                with workspace_lock(lock):
                    pass
            except WorkspaceBusy:
                return 'In use by a run.'
    if not deep:
        return ''
    if reason := tree_protection_reason(workspace):
        return reason
    # The same tree check removal applies, so the inventory never offers what removal refuses.
    try:
        _foreign_tree(workspace)
    except ValueError as error:
        return str(error)
    return ''


def _remove_unfinished(project, directory, workspace, removed):
    """Remove a whole stale unfinished workspace under its own locks, retiring runs that used it."""
    from .run_retirement import retire_run
    found, due = _unfinished(project, directory)
    if workspace not in found:
        raise ValueError('Workspace is no longer an unfinished preparation. Refresh storage.')
    receipt = found[workspace]
    reason = _unfinished_reason(project, workspace, receipt, due, _runs_using(project, [workspace]), deep=False)
    if reason:
        raise ValueError(reason)
    with workspace_lock(_plain(operation_lock_path(workspace))), workspace_lock(_plain(_retention_lock(workspace))):
        # Read the runs again under the locks: one may have started, paused for review or gained a hold.
        runs = _runs_using(project, [workspace])
        reason = _run_need(workspace, runs) or tree_protection_reason(workspace)
        if reason:
            raise ValueError(reason)
        _foreign_tree(workspace)
        if receipt is not None and _read(project, workspace) != receipt:
            raise ValueError('The workspace receipt changed. Refresh storage.')
        if receipt is None and os.path.lexists(_receipt(workspace)):
            raise ValueError('The workspace gained a storage receipt. Refresh storage.')
        # Disable continuation first: a failed run can no longer resume without its workspace.
        for run, report in runs.get(workspace, ()):
            if not report.get('retirement'):
                retire_run(run.parent, run.name, confirmed=True)
        remove_tree(workspace)
        removed.append(str(workspace))
        if receipt is not None:
            _receipt(workspace).unlink(missing_ok=True)


def _foreign_tree(path, owner=None):
    """Check the owned tree without descending through directory links or mounts.

    A directory link may point inside ``path``, or inside ``owner`` (the workspace that holds
    it) on POSIX, where removal unlinks a link and never follows it.
    """
    _plain(path)
    device = path.stat().st_dev
    pending = [path]
    while pending:
        folder = pending.pop()
        if folder.is_mount() or folder.stat().st_dev != device:
            raise ValueError('Generated directory contains a separately mounted filesystem.')
        names = set()
        with os.scandir(folder) as entries:
            for entry in entries:
                names.add(entry.name)
                child = Path(entry.path)
                if entry.is_symlink() or os.name == 'nt' and linked(child):
                    # rmtree unlinks a contained file symlink, including a venv's
                    # chained interpreter links. Only stat its type. Never open the target.
                    try:
                        mode = entry.stat().st_mode
                    except FileNotFoundError:
                        # A dangling link, such as one FFmpeg's configure points at a source
                        # folder that has since gone, can redirect nothing: POSIX removal
                        # unlinks it. Windows cannot tell a broken directory link apart.
                        if os.name == 'nt':
                            raise ValueError('Generated directory contains an ambiguous broken link.')
                        continue
                    if stat.S_ISREG(mode) and entry.is_symlink():
                        continue
                    bounds = [path, *([owner] if owner is not None and os.name != 'nt' else [])]
                    if not stat.S_ISDIR(mode) or not any(child.resolve().is_relative_to(Path(bound).resolve())
                                                         for bound in bounds):
                        raise ValueError('Generated directory contains a redirected directory or special file.')
                elif entry.is_dir(follow_symlinks=False):
                    pending.append(child)
                elif not entry.is_file(follow_symlinks=False):
                    raise ValueError('Generated directory contains a special file.')
        if 'supervisor.lock' in names or {'result.json', 'plan.json'} <= names:
            raise ValueError('Generated directory contains a checkout or separate Manager run.')
        if '.git' in names:
            # A build's patched dependency clone may go; the generated root itself, never.
            reason = 'checkout' if folder == path else nested_clone_reason(folder / '.git')
            if reason:
                raise ValueError('Generated directory contains a checkout or separate Manager run.'
                                 if reason == 'checkout' else 'Generated directory: ' + reason + '.')


def _completed_targets(project, workspace, receipt):
    if (receipt.get('used_ns') != workspace.stat().st_mtime_ns or
            not isinstance(receipt.get('directories'), dict)):
        raise ValueError('Workspace has changed since its completed run.')
    present = _targets(workspace, _patterns(project, receipt))
    # A folder a later descriptor added to ``generated`` was never enrolled: it is left alone,
    # not a reason to keep the folders that were. A recorded folder replaced since is.
    for name, inode in present.items():
        if name in receipt['directories'] and not _same_id(receipt['directories'][name], inode):
            raise ValueError('Generated directory is new or was replaced. Review this workspace manually.')
    return [workspace / name for name in present if name in receipt['directories']]


def _review(project, workspace, *, due, removed=None, selected=None):
    receipt = _read(project, workspace)
    if not receipt.get('output'):
        raise ValueError('Prepared workspace has no enrolled successful run.')
    if not receipt['directories'] and selected is None:
        return []
    output = Path(receipt['output'])
    with _saved_run(project, workspace, output, receipt['plan_identity']) as locked:
        if receipt != locked or not _same_id(receipt.get('output_id'), _id(output)):
            raise ValueError('The completed run or its ownership receipt changed.')
        targets = _completed_targets(project, workspace, receipt)
        if selected is not None:
            available = {path.relative_to(workspace).as_posix(): path for path in targets}
            if selected - available.keys():
                raise ValueError('Selected scratch is missing or is no longer enrolled.')
            targets = [available[name] for name in sorted(selected)]
        with ExitStack() as locks:
            for path in targets:
                lock = _lease_path(path)
                if not lock.is_file():
                    raise ValueError('Generated directory lease file is missing.')
                locks.enter_context(workspace_lock(lock))
                if (due and path.stat().st_mtime_ns > _cutoff(project.descriptor['command_storage'])
                        and workspace not in _ranked(project, workspace.parent)[1]):
                    raise ValueError('Generated directory was recently used.')
                reason = tree_protection_reason(path)
                if reason:
                    raise ValueError(reason)
                _foreign_tree(path, owner=workspace)
            if removed is not None:
                for path in targets:
                    name = path.relative_to(workspace).as_posix()
                    if not _same_id(receipt['directories'][name], _id(_plain(path))):
                        raise ValueError('Generated directory changed before removal.')
                    remove_tree(path)
                    removed.append(str(path))
                    del receipt['directories'][name]
                    receipt['used_ns'] = workspace.stat().st_mtime_ns
                    save_json(_receipt(workspace), receipt)
        return targets


def inventory(project, directory, cancelled):
    # Read-only: reuse digests of unchanged retained artifacts across refreshes.
    with digest_scope(listing=True):
        return _inventory(project, directory, cancelled)


def _inventory(project, directory, cancelled):
    rows = []
    candidates = _candidates(project, directory)
    unfinished, due = _unfinished(project, directory)
    runs = _runs_using(project, due)
    for workspace in _workspaces(directory):
        if cancelled():
            raise ValueError('Project request cancelled.')
        if workspace in unfinished:
            try:
                reason = _unfinished_reason(project, workspace, unfinished[workspace], due, runs)
            except (OSError, RuntimeError, ValueError) as error:
                reason = str(error)
            rows.append(dict(group=GROUP, name=workspace.name, path=str(workspace), protected=reason,
                             category='Unfinished workspace' if unfinished[workspace] else 'Workspace without receipt'))
            continue
        try:
            paths = _review(project, workspace, due=workspace in candidates)
            reason = '' if workspace in candidates else 'Kept by count or age'
        except (OSError, RuntimeError, ValueError) as error:
            paths, reason = [workspace], str(error)
        for path in paths:
            rows.append(dict(group=GROUP, name=str(path.relative_to(directory)), path=str(path),
                             protected=reason, category='Rebuildable caches' if path != workspace else 'Workspace'))
    return rows


def delete(project, directory, selections, cancelled):
    """Remove only reviewed, eligible command scratch through its owning receipt."""
    if not isinstance(selections, dict) or set(selections) != {GROUP}:
        raise ValueError('Select exact Command scratch entries from the project inventory.')
    names = selections[GROUP]
    if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
        raise ValueError('Select exact Command scratch entries from the project inventory.')
    by_workspace, whole = defaultdict(set), []
    for name in names:
        if WORKSPACE.fullmatch(name):
            whole.append(directory / name)  # an unfinished workspace, removed as a whole
            continue
        parts = name.split('/')
        if len(parts) < 2 or not WORKSPACE.fullmatch(parts[0]) or any(
                not COMPONENT.fullmatch(part) or part.endswith((' ', '.')) for part in parts[1:]):
            raise ValueError('Select an exact generated directory from the project inventory.')
        by_workspace[directory / parts[0]].add('/'.join(parts[1:]))
    removed, skipped = [], []
    with workspace_lock(_plain(directory / '.command-storage.lock')):
        candidates = _candidates(project, directory)
        for workspace, selected in by_workspace.items():
            if cancelled():
                break
            try:
                if workspace not in candidates:
                    raise ValueError('Scratch is protected by retention or is no longer enrolled.')
                _review(project, workspace, due=True, removed=removed, selected=selected)
            except (OSError, RuntimeError, ValueError) as error:
                skipped.append(f'{workspace.name}: {error}')
        for workspace in whole:
            if cancelled():
                break
            try:
                _remove_unfinished(project, directory, workspace, removed)
            except (OSError, RuntimeError, ValueError) as error:
                skipped.append(f'{workspace.name}: {error}')
    return dict(removed=removed, skipped=skipped)


def _payload_paths(workspace, output):
    return workspace / 'source', workspace / 'artifacts', output / 'artifacts'


def _payload_ids(workspace, output):
    paths = [_plain(path) for path in _payload_paths(workspace, output)]
    return {str(path): _id(path) for path in paths if path.is_dir()}


def _compact(project, workspace, receipt, removed):
    output = Path(receipt['output'])
    with _saved_run(project, workspace, output, receipt['plan_identity'], discard_payload=True) as locked:
        if receipt != locked or not _same_id(receipt['output_id'], _id(output)):
            raise ValueError('The completed run or its ownership receipt changed.')
        paths = [_plain(path) for path in _payload_paths(workspace, output)]
        targets = [path for path in paths if path.exists()]
        for target in targets:
            if not _same_id(receipt['payload_ids'].get(str(target)), _id(target)):
                raise ValueError('Completed run payload directory was replaced.')
            _foreign_tree(target, owner=workspace if workspace in target.parents else None)
        record = output / 'result.json'
        _, result = load_run(record)
        # Disable continuation before dropping the workspace. A partial removal
        # can be retried because compaction does not need to read artifact bytes.
        if not result.get('retirement'):
            result['retirement'] = dict(at=datetime.now(timezone.utc).isoformat(),
                reason='Local storage retention removed the disposable payload. Run evidence remains.')
            save_json(record, result)
        for target in targets:
            remove_tree(target)
            removed.append(str(target))
        save_json(_receipt(workspace), dict(receipt, compacted=True, directories={},
                  used_ns=workspace.stat().st_mtime_ns, payload_bytes=0))


def _compact_completed(project, directory, current, cancelled, removed, skipped):
    policy = project.descriptor['command_storage']
    if 'keep_completed' not in policy:
        return
    budget = policy.get('max_completed_bytes')
    grouped = defaultdict(list)
    for workspace in _workspaces(directory):
        if cancelled():
            raise ValueError('Project request cancelled.')
        try:
            receipt = _read(project, workspace)
            if not receipt.get('output') or receipt.get('compacted'):
                continue
            if not receipt.get('payload_ids'):
                receipt = _adopt_payload(project, workspace, receipt, budget is not None)
            grouped[receipt['operation']].append((workspace, receipt))
        except (OSError, RuntimeError, ValueError):
            continue
    candidates, total = [], 0
    for entries in grouped.values():
        entries.sort(key=lambda row: (row[1]['used_ns'], row[0].name), reverse=True)
        for index, (workspace, receipt) in enumerate(entries):
            size = receipt.get('payload_bytes', 0)
            total += size
            if index and workspace != current:
                candidates.append((receipt['used_ns'], workspace, receipt, size, index >= policy['keep_completed']))
    for _, workspace, receipt, size, expired in sorted(candidates):
        if not expired and (budget is None or total <= budget):
            continue
        if cancelled():
            raise ValueError('Project request cancelled.')
        try:
            _compact(project, workspace, receipt, removed)
            total -= size
        except (OSError, RuntimeError, ValueError) as error:
            skipped.append(dict(workspace=str(workspace), reason=str(error)))


def _adopt_payload(project, workspace, receipt, measure):
    """Record the payload of a run enrolled before keep_completed was set, so it can compact.

    Enrollment records the payload folders' identities only under keep_completed. A run
    completed before the policy changed has none, and without this it would keep its
    payload for good. The workspace's operation lock keeps a resume out while recording.
    """
    with workspace_lock(_plain(operation_lock_path(workspace))):
        current = _read(project, workspace)
        if current != receipt:
            raise ValueError('The workspace receipt changed. Refresh storage.')
        payload_ids = _payload_ids(workspace, Path(receipt['output']))
        if not payload_ids:
            raise ValueError('Completed run has no payload to compact.')
        adopted = dict(receipt, payload_ids=payload_ids)
        if measure:
            adopted['payload_bytes'] = sum(allocated_bytes(Path(path)) for path in payload_ids)
        save_json(_receipt(workspace), adopted)
    return adopted


def maintain(project, directory, run, cancelled):
    if not isinstance(run, dict) or any(not isinstance(run.get(k), str) for k in ('workspace', 'output', 'plan_identity')):
        raise ValueError('Command storage requires the exact saved run.')
    workspace, output = _plain(Path(run['workspace'])), _plain(Path(run['output']))
    if workspace.parent != directory or not WORKSPACE.fullmatch(workspace.name):
        raise ValueError('Foreign command workspace.')
    try:
        with workspace_lock(_plain(directory / '.command-storage.lock')):
            result = _sweep(project, directory, workspace, output, run['plan_identity'], cancelled)
    except (ProtectedRun, WorkspaceBusy) as error:
        return dict(status='incomplete', reason=str(error), removed=[])
    # Native builds in removed workspaces leave Xcode DerivedData outside the checkout.
    from .xcode_derived_data import sweep as sweep_derived_data
    try:
        derived = sweep_derived_data(project.root, cancelled=cancelled)
    except OSError as error:
        derived = dict(removed=[], skipped=[f'Xcode build data: {error}'])
    result['removed'].extend(derived['removed'])
    result['skipped'].extend(dict(workspace='', reason=reason) for reason in derived['skipped'])
    # Profiling outside any workspace leaves kernel traces in the user temp folder.
    from .instruments_scratch import sweep as sweep_traces
    try:
        traces = sweep_traces(cancelled=cancelled)
    except OSError as error:
        traces = dict(removed=[], skipped=[f'Instruments traces: {error}'])
    result['removed'].extend(traces['removed'])
    result['skipped'].extend(dict(workspace='', reason=reason) for reason in traces['skipped'])
    return result


def _sweep(project, directory, workspace, output, identity, cancelled):
    with _saved_run(project, workspace, output, identity) as receipt:
        if receipt['adapter'].get('descriptor_sha256') != project.row['descriptor']:
            raise ValueError('The saved plan has a different project descriptor.')
        if receipt.get('output') and (receipt['output'] != str(output) or not _same_id(receipt['output_id'], _id(output))):
            raise ValueError('Workspace already belongs to a different saved run.')
        if 'operations' not in receipt:
            plan, _ = load_run(output / 'result.json')
            receipt = dict(receipt, operations=_built_operations(project, plan))
        targets = _targets(workspace, _patterns(project, receipt))
        if 'directories' in receipt and any(not _same_id(receipt['directories'].get(k), v) for k, v in targets.items()):
            raise ValueError('Generated directory ownership changed since enrollment.')
        for name in targets:
            with workspace_lock(_lease_path(workspace / name)):
                pass  # Establish the entry lock before recording the final workspace timestamp.
        enrolled = dict(receipt, output=str(output), output_id=_id(output),
                        directories=targets, used_ns=workspace.stat().st_mtime_ns)
        policy = project.descriptor['command_storage']
        if 'keep_completed' in policy:
            payload_ids = _payload_ids(workspace, output)
            enrolled.setdefault('payload_ids', payload_ids)
            if 'max_completed_bytes' in policy and 'payload_bytes' not in enrolled:
                enrolled['payload_bytes'] = sum(allocated_bytes(Path(path)) for path in payload_ids)
        save_json(_receipt(workspace), enrolled)
        # Keep the triggering run admitted while acting on older workspaces.
        removed, skipped = [], []
        _retire(project, directory, workspace, cancelled, removed, skipped)
    return dict(status='passed', removed=removed, skipped=skipped)


def _retire(project, directory, current, cancelled, removed, skipped):
    """Compact completed runs, remove due scratch, and remove whole unfinished workspaces that are due."""
    _compact_completed(project, directory, current, cancelled, removed, skipped)
    for old in sorted(_candidates(project, directory) - {current}):
        if cancelled():
            raise ValueError('Project request cancelled.')
        try:
            _review(project, old, due=True, removed=removed)
        except (OSError, RuntimeError, ValueError) as error:
            skipped.append(dict(workspace=str(old), reason=str(error)))
    # Abandoned plans and the workspaces of runs that ended retire too, never one a run still needs.
    for old in sorted(_unfinished(project, directory)[1] - {current}):
        if cancelled():
            raise ValueError('Project request cancelled.')
        try:
            _remove_unfinished(project, directory, old, removed)
        except (OSError, RuntimeError, ValueError) as error:
            skipped.append(dict(workspace=str(old), reason=str(error)))


# A pass the user asks for keeps only each operation's newest completed run, whatever the
# project's count and age limits. A preparation that never ran still gets its grace period.
LATEST = dict(keep=1, age_days=0, keep_completed=1)


class _Narrowed:
    """The project with its command-storage limits replaced for one requested pass."""

    def __init__(self, project, limits):
        self._project = project
        self.descriptor = dict(project.descriptor,
                               command_storage=dict(project.descriptor['command_storage'], **limits))

    def __getattr__(self, name):
        return getattr(self._project, name)


def _scope(project, latest):
    return _Narrowed(project, LATEST) if latest else project


def sweep(project, directory, cancelled, *, latest=False):
    """Run retention with no triggering run, as the free-space guard does: the same rules as after a run.

    ``latest`` keeps only each operation's newest completed run, as a cleanup the user asks for.
    """
    project = _scope(project, latest)
    try:
        with workspace_lock(_plain(directory / '.command-storage.lock')):
            removed, skipped = [], []
            _retire(project, directory, None, cancelled, removed, skipped)
    except WorkspaceBusy as error:
        return dict(status='incomplete', reason=str(error), removed=[], skipped=[])
    return dict(status='passed', removed=removed, skipped=skipped)


def preview(project, directory, cancelled, *, latest=False):
    """What retention would remove now, and what it keeps, without changing anything.

    Rows are ``{workspace, path, action, bytes, reason}``: ``compact`` drops a completed run's capture
    and packages and keeps its record and logs; ``scratch`` drops a completed run's generated
    folders; ``remove`` drops an unfinished workspace whole; ``keep`` says why one stays.
    """
    project = _scope(project, latest)
    rows, compacted = [], set()
    policy = project.descriptor['command_storage']

    def size(paths):
        return sum(allocated_bytes(path) for path in paths if path.exists())

    if 'keep_completed' in policy:
        grouped = defaultdict(list)
        for workspace in _workspaces(directory):
            try:
                receipt = _read(project, workspace)
            except (OSError, ValueError):
                continue
            if receipt.get('output') and not receipt.get('compacted'):
                grouped[receipt['operation']].append((workspace, receipt))
        for operation, entries in grouped.items():
            entries.sort(key=lambda row: (row[1]['used_ns'], row[0].name), reverse=True)
            for workspace, receipt in entries[policy['keep_completed']:]:
                if cancelled():
                    raise ValueError('Project request cancelled.')
                output = Path(receipt['output'])
                targets = [path for path in _payload_paths(workspace, output) if path.exists()]
                try:
                    with _saved_run(project, workspace, output, receipt['plan_identity'], discard_payload=True):
                        for target in targets:
                            _foreign_tree(target, owner=workspace if workspace in target.parents else None)
                except (OSError, RuntimeError, ValueError, WorkspaceBusy) as error:
                    rows.append(dict(workspace=workspace.name, path=str(workspace), action='keep', bytes=size([workspace]),
                                     reason=f'Would compact, but: {error}'))
                    continue
                compacted.add(workspace)
                rows.append(dict(workspace=workspace.name, path=str(workspace), action='compact', bytes=size(targets),
                                 reason=f'Run {output.name} passed and is beyond the newest '
                                        f'{policy["keep_completed"]} completed {operation} runs; its record and '
                                        'logs stay, its capture and packages go.'))
    for workspace in sorted(_candidates(project, directory) - compacted):
        try:
            targets = _review(project, workspace, due=True)
        except (OSError, RuntimeError, ValueError) as error:
            rows.append(dict(workspace=workspace.name, path=str(workspace), action='keep', bytes=size([workspace]), reason=str(error)))
            continue
        if targets:
            rows.append(dict(workspace=workspace.name, path=str(workspace), action='scratch', bytes=size(targets),
                             reason='Its run passed and it is beyond the count and age the policy keeps; only its '
                                    'enrolled generated folders go.'))
    unfinished, due = _unfinished(project, directory)
    runs = _runs_using(project, unfinished)
    for workspace, receipt in sorted(unfinished.items()):
        reason = _unfinished_reason(project, workspace, receipt, due, runs)
        ended = [report['status'] for _, report in runs.get(workspace, ()) if report]
        rows.append(dict(workspace=workspace.name, path=str(workspace), action='keep' if reason else 'remove', bytes=size([workspace]),
                         reason=reason or ('Its runs ended (' + ', '.join(sorted(set(ended))) + ') and none is open '
                                           'or held' if ended else 'Prepared and never run') +
                         ', and it is beyond the newest count or age the policy keeps.'))
    return rows
