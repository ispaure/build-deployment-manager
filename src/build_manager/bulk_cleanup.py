# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Bulk cleanup of caches and build outputs across every registered project.

Analysis sizes each checkout, its recommended rebuildable caches (the same
selection as a storage window's Clean up caches…, plus Xcode DerivedData that
its removed tmp/ build trees left in Xcode's shared cache), its other eligible build
outputs (the files Review cleanup… could remove) and the bulky files in its saved
runs and test results (what Remove bulky files… could remove: copied installers,
logs and media, and idle unstructured evidence folders whole). It also totals the
space every protection keeps, by reason. Cleanup runs each project's selection
through the reviewed preview and guarded execute, one project at a time, so the
project owners keep every removal check. Analysis also sizes every iOS simulator
by owner, so app copies installed into Xcode's defaults are not invisible; it
never erases or deletes a simulator. Headless: no Qt, no project imports.
"""
from dataclasses import dataclass, field, replace
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import re
import subprocess
import threading

from commonUtils.runtime.operations import OperationCancelled


@dataclass(frozen=True)
class ProjectAnalysis:
    key: str
    name: str
    root: str
    project_bytes: int = 0          # the checkout plus cleanable locations kept outside it
    cache_bytes: int = 0            # non-overlapping recommended cache folders
    output_bytes: int = 0           # non-overlapping caches and eligible build outputs together
    cache_rows: tuple = field(default=(), repr=False)
    output_rows: tuple = field(default=(), repr=False)
    cache_unknown: int = 0          # selected folders whose size is not known
    output_unknown: int = 0
    error: str = ''
    evidence_bytes: int = 0         # bulky files in saved runs and test results
    evidence_rows: tuple = field(default=(), repr=False)
    evidence_unknown: int = 0
    kept: tuple = ()                # ((reason label, bytes), …), largest first
    kept_rows: tuple = field(default=(), repr=False)  # ((path, owner reason, bytes), …)
    project_id: str = ''            # the descriptor's project_id, for its recorded simulators
    xcode_rows: tuple = field(default=(), repr=False)  # orphaned Xcode DerivedData, counted as caches
    # Older completed runs a latest-only retention pass compacts or clears, counted as builds.
    retention_rows: tuple = field(default=(), repr=False)

    @property
    def build_bytes(self):
        """Build outputs beyond the caches: what including them adds."""
        return max(0, self.output_bytes - self.cache_bytes)

    @property
    def kept_bytes(self):
        return sum(amount for _, amount in self.kept)

    def rows(self, builds=True, evidence=True):
        if self.error:
            return ()
        return ((self.output_rows + self.retention_rows if builds else self.cache_rows) + self.xcode_rows
                + (self.evidence_rows if evidence else ()))

    def saved(self, builds=True, evidence=True):
        if self.error:
            return 0
        return (self.output_bytes if builds else self.cache_bytes) + (self.evidence_bytes if evidence else 0)

    def unknown(self, builds=True, evidence=True):
        return ((self.output_unknown if builds else self.cache_unknown)
                + (self.evidence_unknown if evidence else 0))

    def after(self, builds=True, evidence=True):
        return max(0, self.project_bytes - self.saved(builds, evidence))

    def cleanable(self, builds=True, evidence=True):
        return bool(self.rows(builds, evidence))


def totals(analyses, builds=True, evidence=True):
    """Current space, space cleanup is expected to save, what remains afterward and what stays protected."""
    current = sum(item.project_bytes for item in analyses)
    saved = sum(item.saved(builds, evidence) for item in analyses)
    kept = sum(item.kept_bytes for item in analyses if not item.error)
    return dict(current=current, saved=saved, after=max(0, current - saved), kept=kept)


# Owner protection reasons, grouped into what a person can act on. First match wins.
RECENT = 'Written in the last day'
NEWEST = 'Newest builds kept'
HELD = 'Needed by a saved run'
CLONE = 'Contains Git work'
PINNED = 'Pinned with .keep'
OTHER = 'Other protection'
_KEPT_REASONS = (
    (RECENT, ('recently written',)),
    (NEWEST, ('kept by count or age',)),
    (PINNED, ('.keep', 'pinned')),
    (CLONE, ('checkout', 'git ')),
    (HELD, ('saved run', 'review', 'continuation', 'retained', 'active', 'in use', 'hold', 'needs this')),
)
KEPT_ADVICE = {
    RECENT: 'Frees up once it is a day old; analyze again tomorrow.',
    NEWEST: 'The newest builds stay for retries; older ones free up as new builds replace them.',
    HELD: 'Finish, deliver or retire the saved run in History to release it.',
    CLONE: 'Holds a checkout or a Git clone with local commits or stashes: review it by hand.',
    PINNED: 'Remove the .keep file to let cleanup take it.',
    OTHER: 'Open the project\'s storage window for details.',
}

# The same advice as a short call for the status column.
KEPT_CALL = {
    RECENT: 'frees up tomorrow',
    NEWEST: 'newest builds stay',
    HELD: 'review runs in History',
    CLONE: 'review Git work by hand',
    PINNED: 'remove .keep to free',
    OTHER: 'see the storage window',
}


def kept_label(reason):
    text = (reason or '').casefold()
    for label, needles in _KEPT_REASONS:
        if any(needle in text for needle in needles):
            return label
    return OTHER


def _protection(row):
    return row.get('protected') or row.get('protected_descendant') or ''


def kept_space(snapshot, chosen=()):
    """Protected locations not inside another protected or chosen one, by reason, largest first."""
    by_key = snapshot['by_key']
    skip = {row['key'] for row in chosen}
    found = []
    for row in snapshot['rows']:
        reason = _protection(row)
        if row['source'] not in {'output', 'evidence'} or not reason or row['key'] in skip:
            continue
        parent, seen, covered = row.get('parent_key'), set(), False
        while parent is not None and parent not in seen:
            seen.add(parent)
            above = by_key.get(parent) or {}
            if parent in skip or _protection(above):
                covered = True
                break
            parent = above.get('parent_key')
        if not covered:
            found.append((row['path'], reason, row.get('allocated_bytes') or 0))
    groups = {}
    for _, reason, amount in found:
        label = kept_label(reason)
        groups[label] = groups.get(label, 0) + amount
    return (tuple(sorted(groups.items(), key=lambda entry: -entry[1])),
            tuple(sorted(found, key=lambda entry: -entry[2])))


def _inside(path, root):
    try:
        return Path(path).is_relative_to(root)
    except (TypeError, ValueError):
        return False


def top_level(rows, by_key):
    """Rows not nested under another selected row, so nested folders count once."""
    chosen = {row['key'] for row in rows}
    result = []
    for row in rows:
        parent, seen = row.get('parent_key'), set()
        while parent is not None and parent not in seen and parent not in chosen:
            seen.add(parent)
            parent = (by_key.get(parent) or {}).get('parent_key')
        if parent is None or parent in seen:
            result.append(row)
    return result


def eligible_outputs(project, snapshot):
    """Every build output Review cleanup… could remove now, caches included."""
    from .adapter_sdk import supports
    from .storage_cleanup import unavailable
    if not supports(project, 'delete_storage'):
        return []
    return [row for row in snapshot['rows'] if row['source'] == 'output' and not unavailable(row, 'outputs')]


def eligible_evidence(snapshot):
    """Saved runs and test results whose bulky files Remove bulky files… could remove now."""
    from .storage_cleanup import unavailable
    return [row for row in snapshot['rows'] if row['source'] == 'evidence' and not unavailable(row, 'bulky')]


def _sizes(rows, measure='allocated_bytes'):
    def value(row):
        return row['action'].get('bulky_bytes') if measure == 'bulky_bytes' else row.get('allocated_bytes')
    known = [value(row) for row in rows if value(row) is not None]
    return sum(known), len(rows) - len(known)


def checkout_bytes(root, cancelled=lambda: False):
    from .project_space import measure
    return measure(root, depth=0, cancelled=cancelled).size


def analyze_project(project, *, key, name, cache=None, cancelled=lambda: False,
                    report=lambda done, total, message: None, size=checkout_bytes, derived_data=None):
    """Size one project, its recommended caches and its eligible build outputs without changing anything."""
    root = Path(project.root)
    # Walking the checkout reads only file metadata, which releases the GIL: run it
    # beside the adapter and index work instead of after it.
    stop = threading.Event()
    walk = ThreadPoolExecutor(max_workers=1, thread_name_prefix='checkout-size')
    measured = walk.submit(size, root, lambda: stop.is_set() or cancelled())
    walk.shutdown(wait=False)
    try:
        return _analyze(project, root, measured, key=key, name=name, cache=cache, cancelled=cancelled,
                        report=report, derived_data=derived_data)
    finally:
        stop.set()


def older_builds(project, outputs, *, cancelled=lambda: False):
    """What a latest-only retention pass would compact or clear: every completed run but the
    newest of each operation, whatever the project's count and age limits.

    Workspaces the build-file review already selects are left to it. A project without command
    storage, or whose preview fails, contributes nothing.
    """
    from .adapter_sdk import supports
    if not supports(project, 'storage_retention'):
        return ()
    try:
        preview = project.call('storage_retention', latest=True, cancelled=cancelled, timeout=3600)
    except (OSError, ValueError):
        return ()
    selected = [row['path'] for row in outputs]
    rows = []
    for entry in preview.get('entries', ()):
        path = entry.get('path')
        if entry.get('action') == 'keep' or not path or any(
                other == path or other.startswith(path + '/') for other in selected):
            continue
        rows.append(dict(path=path, label=f"Older build {entry['workspace']}", allocated_bytes=entry.get('bytes') or 0,
                         source='retention', action=dict(kind=entry['action']), reason=entry.get('reason', '')))
    return tuple(rows)


def _analyze(project, root, measured, *, key, name, cache, cancelled, report, derived_data):
    from .storage_cleanup import recommended_caches
    from .xcode_derived_data import orphaned as orphaned_derived_data
    from .storage_inventory import gather, storage_cache
    owned = cache is None
    cache = storage_cache() if owned else cache
    try:
        # An estimate: trust saved scans while folders keep their identity. Removal
        # runs its own preflight, and remeasured sizes never change what it removes.
        snapshot = gather(project, cache=cache, cancelled=cancelled, report=report, validate_files=False)
    finally:
        if owned:
            cache.close()
    by_key = snapshot['by_key']
    caches = top_level(recommended_caches(project, snapshot), by_key)
    report(0, 0, 'Checking Xcode build data…')
    xcode = orphaned_derived_data(root, cache_root=derived_data, cancelled=cancelled)
    outputs = top_level(eligible_outputs(project, snapshot), by_key)
    report(0, 0, 'Checking older builds…')
    retention = older_builds(project, outputs, cancelled=cancelled)
    outputs_and_evidence = top_level(outputs + eligible_evidence(snapshot), by_key)
    evidence = [row for row in outputs_and_evidence if row['source'] == 'evidence']
    cache_bytes, cache_unknown = _sizes(caches)
    output_bytes, output_unknown = _sizes(outputs)
    xcode_bytes = sum(row['allocated_bytes'] for row in xcode)
    cache_bytes, output_bytes = cache_bytes + xcode_bytes, output_bytes + xcode_bytes
    output_bytes += sum(row['allocated_bytes'] for row in retention)
    evidence_bytes, evidence_unknown = _sizes(evidence, 'bulky_bytes')
    kept, kept_rows = kept_space(snapshot, outputs_and_evidence)
    outside, _ = _sizes([row for row in snapshot['rows']
                         if row.get('parent_key') is None and not _inside(row['path'], root)])
    report(0, 0, 'Measuring the checkout…')
    checkout = measured.result()
    if cancelled():
        raise OperationCancelled()
    return ProjectAnalysis(key, name, str(root), checkout + outside, cache_bytes, output_bytes,
                           tuple(caches), tuple(outputs), cache_unknown, output_unknown,
                           evidence_bytes=evidence_bytes, evidence_rows=tuple(evidence),
                           evidence_unknown=evidence_unknown, kept=kept, kept_rows=kept_rows,
                           xcode_rows=tuple(xcode), retention_rows=retention)


def analyze_all(registry, *, open_project=None, cancelled=lambda: False,
                report=lambda done, total, message: None, publish=lambda analysis: None,
                step=lambda done, total, message: None, **options):
    """Analyze every registered project in order; a failing project is recorded, not raised.

    report counts projects; step forwards the current project's own progress unchanged,
    such as a storage scope count or the folder whose file metadata is being checked.
    """
    if open_project is None:
        from .bridge import ProjectBridge
        open_project = ProjectBridge
    projects = registry.read()['projects']
    results = []
    for index, (key, row) in enumerate(projects.items()):
        if cancelled():
            raise OperationCancelled()
        name = row.get('name') or key
        report(index, len(projects), f'{name} · Reading project storage…')

        def project_report(done, total, message, name=name, index=index):
            report(index, len(projects), f'{name} · {message}')
            step(done, total, message)
        step(0, 0, 'Reading project storage…')
        try:
            project = open_project(registry, key)
            analysis = analyze_project(project, key=key, name=name, cancelled=cancelled,
                                       report=project_report, **options)
            analysis = replace(analysis, project_id=str(row.get('project_id') or ''))
        except OperationCancelled:
            raise
        except Exception as error:  # one unreadable project must not hide the others
            if cancelled():
                raise OperationCancelled() from error
            analysis = ProjectAnalysis(key, name, str(row.get('root', '')), error=str(error) or type(error).__name__)
        results.append(analysis)
        publish(analysis)
    report(len(projects), len(projects), 'Analysis finished')
    return results


def _remaining_bytes(rows):
    return sum(row.get('allocated_bytes') or 0 for row in rows if Path(row['path']).exists())


def _invalidate(cache, rows):
    owned = cache is None
    if owned:
        from .storage_inventory import storage_cache
        cache = storage_cache()
    try:
        for row in rows:
            cache.invalidate(Path(row['path']))
    finally:
        if owned:
            cache.close()


def _clean_selection(project, rows, action, *, cache, cancelled, report, result):
    """Preview and execute one reviewed action, adding its outcome and regained space to result."""
    from .storage_cleanup import execute, prepare_preview
    try:
        preview = prepare_preview(project, list(rows), action, cancelled=cancelled, report=report)
    except OperationCancelled:
        result['cancelled'] = True
        return
    if not preview.rows:
        result['skipped'].extend(preview.skipped or ('Nothing is available to remove.',))
        return
    try:
        outcome = execute(project, preview, cancelled=cancelled, report=report)
    finally:
        _invalidate(cache, preview.rows)
    for name in ('removed', 'skipped', 'failed'):
        result[name].extend(outcome.get(name, ()))
    result['cancelled'] = result['cancelled'] or outcome.get('cancelled', False)
    if outcome.get('blocked'):
        result['blocked'] = outcome['blocked']
    if action == 'bulky':
        # A run keeps its records, so count the bulky files of each entry its owner removed.
        removed = set(outcome.get('removed', ()))
        result['regained'] += sum(row['action'].get('bulky_bytes') or 0 for row in preview.rows
                                  if row['path'] in removed)
    else:
        before = sum(row.get('allocated_bytes') or 0 for row in preview.rows)
        result['regained'] += max(0, before - _remaining_bytes(preview.rows))


def clean_project(project, analysis, *, builds=True, evidence=True, cache=None, cancelled=lambda: False,
                  report=lambda done, total, message: None):
    """Remove one project's analyzed selection through the guarded cleanup.

    Saved runs and test results go first, through Remove bulky files, which keeps
    run records: removing a stale workspace retires the runs that used it, which
    rewrites their records and would make their reviewed files look changed. Then
    caches alone use the cache review; with build outputs the build-file review,
    which covers caches too. Regained space counts the analyzed size of each
    selected folder that is gone afterward, and the bulky files of each evidence
    entry its owner cleaned.
    """
    result = dict(regained=0, removed=[], skipped=[], failed=[], cancelled=False)
    if analysis.error:
        return result
    if evidence and analysis.evidence_rows:
        _clean_selection(project, analysis.evidence_rows, 'bulky', cache=cache,
                         cancelled=cancelled, report=report, result=result)
    files = analysis.output_rows if builds else analysis.cache_rows
    if files and not result['cancelled'] and not cancelled():
        _clean_selection(project, files, 'outputs' if builds else 'caches', cache=cache,
                         cancelled=cancelled, report=report, result=result)
    if builds and analysis.retention_rows and not result['cancelled'] and not cancelled():
        _clean_older_builds(project, analysis.retention_rows, cancelled=cancelled, report=report, result=result)
    if analysis.xcode_rows and not result['cancelled'] and not cancelled():
        from .xcode_derived_data import remove as remove_derived_data
        report(0, 0, 'Removing orphaned Xcode build data…')
        outcome = remove_derived_data(analysis.xcode_rows, cancelled=cancelled)
        removed = set(outcome['removed'])
        result['removed'].extend(outcome['removed'])
        result['skipped'].extend(outcome['skipped'])
        result['regained'] += sum(row['allocated_bytes'] for row in analysis.xcode_rows if row['path'] in removed)
    return result


def _clean_older_builds(project, rows, *, cancelled, report, result):
    """Apply the latest-only retention pass, counting each analyzed workspace it changed."""
    report(0, 0, 'Removing older builds…')
    try:
        outcome = project.call('storage_retention', apply=True, latest=True, cancelled=cancelled, timeout=3600)
    except (OSError, ValueError) as error:
        result['failed'].append(f'Older builds: {error}')
        return
    removed = [str(path) for path in outcome.get('removed', ())]
    result['removed'].extend(removed)
    for skipped in outcome.get('skipped', ()):
        result['skipped'].append(f"{Path(skipped['workspace']).name}: {skipped['reason']}"
                                 if isinstance(skipped, dict) else str(skipped))
    if outcome.get('status') == 'incomplete':
        result['skipped'].append(f"Older builds: {outcome.get('reason')}")
    result['regained'] += sum(row['allocated_bytes'] for row in rows if any(
        path == row['path'] or path.startswith(row['path'] + '/') for path in removed))


def clean_all(registry, analyses, *, builds=True, evidence=True, open_project=None, cancelled=lambda: False,
              report=lambda done, total, message: None, publish=lambda key, result: None,
              step=lambda done, total, message: None, **options):
    """Clean each analyzed project in turn; stops before the next project once cancelled."""
    if open_project is None:
        from .bridge import ProjectBridge
        open_project = ProjectBridge
    planned = [item for item in analyses if item.cleanable(builds, evidence)]
    results = {}
    for index, analysis in enumerate(planned):
        if cancelled():
            for item in planned[index:]:
                results[item.key] = dict(regained=0, removed=[], skipped=['Stopped before this project.'],
                                         failed=[], cancelled=True)
                publish(item.key, results[item.key])
            break
        publish(analysis.key, None)  # started
        # Name the new project at once; the last project's step must not linger beside it.
        report(index, len(planned), f'{analysis.name} · Opening project…')
        step(0, 0, 'Opening project…')

        def project_report(done, total, message, analysis=analysis, index=index):
            report(index, len(planned), f'{analysis.name} · {message}')
            step(done, total, message)
        try:
            project = open_project(registry, analysis.key)
            result = clean_project(project, analysis, builds=builds, evidence=evidence, cancelled=cancelled,
                                   report=project_report, **options)
        except Exception as error:  # report it and continue with the next project
            result = dict(regained=0, removed=[], skipped=[], failed=[str(error) or type(error).__name__],
                          cancelled=cancelled())
        results[analysis.key] = result
        publish(analysis.key, result)
    for key, label, clean in ((INSTRUMENTS, 'Removing leftover Instruments traces…', clean_instruments_scratch),
                              (COREDEVICE, 'Removing superseded device install copies…', clean_coredevice_copies)):
        if cancelled():
            break
        report(len(planned), len(planned), label)
        step(0, 0, label)
        outcome = clean(cancelled=cancelled)
        if outcome['removed'] or outcome['skipped'] or outcome['failed']:
            results[key] = outcome
            publish(key, outcome)
    report(len(planned), len(planned), 'Cleanup stopped' if cancelled() else 'Cleanup finished')
    return results


# Results keys for Mac-wide scratch that belongs to no single project.
INSTRUMENTS = 'instruments-scratch'
INSTRUMENTS_LABEL = 'Leftover Instruments traces'
COREDEVICE = 'coredevice-copies'
COREDEVICE_LABEL = 'Superseded device install copies'
SHARED_RESULTS = {INSTRUMENTS: INSTRUMENTS_LABEL, COREDEVICE: COREDEVICE_LABEL}


def clean_coredevice_copies(*, cancelled=lambda: False, **options):
    """Remove CoreDevice's stashed app copies that no device install can use as a delta base."""
    from .coredevice_deltas import sweep
    try:
        outcome = sweep(cancelled=cancelled, **options)
    except OSError as error:
        return dict(regained=0, removed=[], skipped=[], failed=[str(error)], cancelled=cancelled())
    return dict(outcome, failed=[], cancelled=cancelled())


def clean_instruments_scratch(*, cancelled=lambda: False, **options):
    """Remove idle kernel traces that xctrace and Instruments leave in the user temp folder."""
    from .instruments_scratch import sweep
    try:
        outcome = sweep(cancelled=cancelled, **options)
    except OSError as error:
        return dict(regained=0, removed=[], skipped=[], failed=[str(error)], cancelled=cancelled())
    return dict(outcome, failed=[], cancelled=cancelled())


# iOS simulators -------------------------------------------------------------

RECORDED, XCODE_DEFAULT, UNOWNED = 'recorded', 'xcode-default', 'unowned'
OWNER_LABELS = {RECORDED: 'Recorded', XCODE_DEFAULT: 'Xcode default', UNOWNED: 'Unowned'}
# Below this, an Xcode default holds nothing worth a call.
NOTABLE_BYTES = 200 * 1000 * 1000
_DEVICE_PATH = re.compile(r'CoreSimulator/Devices/([0-9A-Fa-f-]{36})/')


@dataclass(frozen=True)
class SimulatorUsage:
    udid: str
    name: str
    runtime: str                    # such as 'iOS 27.3'
    owner: str                      # RECORDED, XCODE_DEFAULT or UNOWNED
    project: str = ''               # the recording project's name, for RECORDED
    project_id: str = ''
    size: int = 0                   # the whole device folder, dead app copies included
    dead_bytes: int = 0             # app copies containermanagerd left after reinstalls
    apps: tuple = ()                # ((app bundle name, bytes), …), largest first
    booted: bool = False

    @property
    def app_bytes(self):
        return sum(amount for _, amount in self.apps)


def booted_udids():
    """Simulators with a running launchd_sim, read from the process list; empty when unreadable.

    device.plist's state is not kept current while a device runs, and simctl is
    not run here, so a booted device is one whose processes run from its folder.
    """
    try:
        listing = subprocess.run(['ps', '-axo', 'command'], capture_output=True, text=True, timeout=20,
                                 check=False, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    return frozenset(match.upper() for match in _DEVICE_PATH.findall(listing))


def _runtime_label(identifier):
    """'com.apple.CoreSimulator.SimRuntime.iOS-27-3' as 'iOS 27.3'."""
    tail = str(identifier or '').rsplit('.', 1)[-1]
    platform, _, version = tail.partition('-')
    return f"{platform} {version.replace('-', '.')}".strip() if version else tail


def _apps(folder, cancelled):
    from .project_space import measure
    bundles = folder / 'data/Containers/Bundle/Application'
    found = []
    try:
        containers = list(bundles.iterdir())
    except OSError:
        return ()
    for container in containers:
        try:
            apps = [path for path in container.iterdir() if path.suffix == '.app' and not path.is_symlink()]
        except OSError:
            continue
        for app in apps:
            if cancelled():
                raise OperationCancelled()
            found.append((app.stem, measure(app, depth=0, cancelled=cancelled).size))
    return tuple(sorted(found, key=lambda entry: -entry[1]))


def analyze_simulators(devices_root=None, *, records=None, booted=None, cancelled=lambda: False,
                       report=lambda done, total, message: None):
    """Every simulator in the default device set, its owner, size, dead app copies and apps.

    Reads CoreSimulator's plists and folders and the process list; never runs
    simctl, boots, erases or deletes anything. Returns None without a device set.
    """
    from .project_space import DEAD_APP_COPIES, _ledger_records, measure
    from .simulator_ledger import devices_directory, owner_index, owner_label, simulator_devices, xcode_default_udids
    devices_root = Path(devices_root) if devices_root else devices_directory()
    if not devices_root.is_dir():
        return None
    if records is None:
        records, _ = _ledger_records()
    booted = booted_udids() if booted is None else booted
    by_udid, pending = owner_index(records)
    defaults = xcode_default_udids(devices_root)
    devices = simulator_devices(devices_root)
    rows = []
    for index, (udid, info) in enumerate(devices):
        if cancelled():
            raise OperationCancelled()
        name = str(info.get('name') or udid)
        report(index, len(devices), f'Measuring simulator {name}…')
        folder = devices_root / udid
        record = by_udid.get(udid) or pending.get(name)
        owner = RECORDED if record else XCODE_DEFAULT if udid in defaults else UNOWNED
        dead = folder / DEAD_APP_COPIES
        rows.append(SimulatorUsage(
            udid, name, _runtime_label(info.get('runtime')), owner,
            owner_label(record) if record else '', str((record or {}).get('project_id') or ''),
            measure(folder, depth=0, cancelled=cancelled).size,
            measure(dead, depth=0, cancelled=cancelled).size if dead.is_dir() else 0,
            _apps(folder, cancelled), udid in booted))
    report(len(devices), len(devices), 'Simulators measured')
    return tuple(sorted(rows, key=lambda row: -row.size))


def simulator_call(row):
    """What to do about one simulator's space, or '' when it needs nothing."""
    if row.booted:
        return 'In use now; check again once it is shut down'
    if row.owner == UNOWNED:
        return 'Adopt it for its project (simulator adopt), or delete it in Xcode'
    if row.owner == RECORDED:
        if row.dead_bytes >= NOTABLE_BYTES:
            return f"{row.project}'s simulator: erase it to drop leftover app copies"
        return ''
    if row.size < NOTABLE_BYTES:
        return ''
    holding = ', '.join(name for name, _ in row.apps[:3]) or 'app data'
    return (f'Erase it: an Xcode default holding {holding}. '
            'Projects should test on simulators they record')


def notable_simulators(rows):
    """Simulators worth listing: unowned, recorded, booted, or an Xcode default holding real data."""
    return tuple(row for row in rows or () if row.owner != XCODE_DEFAULT or row.booted
                 or row.size >= NOTABLE_BYTES)


def simulator_totals(rows):
    """Total bytes and device count by owner."""
    result = {owner: dict(bytes=0, count=0) for owner in (RECORDED, XCODE_DEFAULT, UNOWNED)}
    for row in rows or ():
        result[row.owner]['bytes'] += row.size
        result[row.owner]['count'] += 1
    return result


def project_simulator_bytes(rows, analysis):
    """Space in the simulators a project recorded, matched by project ID or else name."""
    return sum(row.size for row in rows or () if row.owner == RECORDED and (
        (row.project_id and row.project_id == analysis.project_id)
        or (not row.project_id and row.project == analysis.name)))
