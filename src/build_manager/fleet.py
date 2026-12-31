# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""``build-manager fleet``: deliver every registered project whose source moved on since its last delivery.

Each project runs its own saved preset as its own ``build-manager start`` process, exactly as
starting it by hand would: the same plan, the same confirmation and delivery review, its run
saved in its own results. They all start at once (or ``jobs`` at a time); the host's work
classes decide what actually runs, so a project waiting on a device or App Store Connect
never holds up another. Nothing is committed or pushed here: a project's results and any
push stay with the person, as with ``start``.

Which preset: ``presets`` (project → preset name) first, then the preset its newest delivery
used, then its only delivery preset. A project with none of these is listed as skipped, with
what to pass. Headless: no Qt and no project imports.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event, Lock, Semaphore

DELIVERY_EFFECTS = {'deploy', 'upload', 'publish'}
SOURCE = Path(__file__).resolve().parents[1]
GIT_TIMEOUT = 20


def _git(root, *args):
    """git output in ``root``, or None when git can't answer (not a checkout, unknown commit)."""
    try:
        # --no-optional-locks: a look never takes the index lock a running build may need.
        done = subprocess.run(['git', '--no-optional-locks', '-C', str(root), *args], capture_output=True, text=True,
                              timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _read(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def delivered(plan, report):
    """Whether a saved run delivered something: one of its delivery steps passed."""
    effect = plan.get('effect')
    kinds = {row.get('id'): (row.get('effect') if row.get('effect') not in (None, 'inherit') else effect)
             for row in plan.get('phases', []) if isinstance(row, dict)}
    return any(kinds.get(row.get('id')) in DELIVERY_EFFECTS and row.get('status') == 'passed'
               for row in report.get('phases', []) if isinstance(row, dict))


def _runs(registry, key):
    """Saved run rows of one registration, newest first (history.recent_runs)."""
    from .bridge import ProjectBridge
    from .history import recent_runs
    from .test_storage import run_listing
    primary, extras, plan_required = run_listing(ProjectBridge(registry, key))
    return recent_runs(primary, 100, extra_directories=extras, plan_required=plan_required) if primary else []


def last_delivery(rows):
    """(newest delivering run row, newest unfinished run row) from rows newest first."""
    busy = newest = None
    for row in rows:
        if not row.get('path') or row.get('retired'):
            continue
        if row.get('status') in ('running', 'queued') and busy is None:
            busy = row
            continue
        folder = Path(row['path']).parent
        plan, report = _read(folder / 'plan.json'), _read(row['path'])
        if plan and report and delivered(plan, report):
            newest = dict(row, commit=row.get('commit') or (report.get('source') or {}).get('commit')
                          or (plan.get('source') or {}).get('commit'))
            break
    return newest, busy


def choose_preset(saved, wanted, last):
    """(preset name, '' or why there is none) for a registration's saved presets."""
    if wanted:
        return (wanted, '') if wanted in saved else ('', f'it has no preset named “{wanted}”')
    used = (last or {}).get('preset')
    if used and used in saved:
        return used, ''
    delivering = [name for name, choices in saved.items() if choices.get('goal') == 'deliver']
    if len(delivering) == 1:
        return delivering[0], ''
    if not delivering:
        return '', 'it has no delivery preset'
    return '', ('its last delivery used no saved preset; choose one of ' + ', '.join(sorted(delivering))
                + ' with --preset PROJECT=NAME')


def _staleness(root, head, commit, git):
    """(stale, reason) comparing the checkout's HEAD with the delivered commit."""
    if not commit:
        return True, 'never delivered'
    if commit == head:
        return False, 'already delivered at this commit'
    if git(root, 'merge-base', '--is-ancestor', commit, head) is not None:
        count = git(root, 'rev-list', '--count', commit + '..' + head)
        return True, (count or 'some') + ' commit(s) since its last delivery'
    return True, 'its last delivery was of ' + commit[:7] + ', which is not in the current branch'


def plan_fleet(api, *, projects=(), exclude=(), presets=None, git=_git, runs=_runs):
    """Every registration and what the fleet does with it.

    ``projects`` (names or registration IDs) are delivered whatever their last delivery;
    without them, every registration whose HEAD moved on since its last delivery is. Rows:
    {project, project_key, root, action ('deliver' or 'skip'), reason, preset, revision, head,
    dirty, last_delivery {run, commit, started_at, preset}, destinations, devices}.
    """
    registry = api.registry
    named = {str(name).casefold() for name in projects}
    left_out = {str(name).casefold() for name in exclude}
    wanted = {str(key).casefold(): value for key, value in (presets or {}).items()}
    found, rows = set(), []
    for key, entry in registry.read()['projects'].items():
        name = str(entry.get('name') or key)
        labels = {name.casefold(), str(key).casefold()}
        if labels & left_out:
            continue
        if named and not labels & named:
            continue
        found |= labels & named
        root = entry.get('root') or ''
        row = dict(project=name, project_key=key, root=root, action='skip', reason='', preset='', revision='',
                   head='', dirty=False, last_delivery=None, destinations=[], devices=[])
        rows.append(row)
        head = git(root, 'rev-parse', 'HEAD') if root and Path(root).is_dir() else None
        if not head:
            row['reason'] = 'its checkout is missing or is not a git checkout'
            continue
        row.update(head=head, dirty=bool(git(root, 'status', '--porcelain', '--untracked-files=no')))
        try:
            history = runs(registry, key)
        except Exception as error:  # a broken registration only skips itself
            row['reason'] = 'its runs could not be read: ' + str(error)[:200]
            continue
        last, busy = last_delivery(history)
        if last:
            row['last_delivery'] = dict(run=str(Path(last['path']).parent), commit=last.get('commit') or '',
                                        started_at=last.get('started_at', ''), preset=last.get('preset', ''))
        if busy:
            row['reason'] = 'a run is still going: ' + str(Path(busy['path']).parent)
            continue
        saved = entry.get('presets') or {}
        preset, missing = choose_preset(saved, wanted.get(name.casefold()) or wanted.get(str(key).casefold()), last)
        if preset:
            choices = saved[preset]
            row.update(preset=preset, revision=str(choices.get('revision') or 'working-tree'),
                       destinations=list(choices.get('selected_destinations') or []))
            try:
                row['devices'] = api.presets(key)['devices'].get(preset, [])
            except Exception:  # the names are a courtesy; the run itself reads the preset
                row['devices'] = []
        stale, why = _staleness(root, head, (last or {}).get('commit'), git)
        if named:
            stale, why = True, 'named on the command line' + ('' if stale else ' (' + why + ')')
        if not stale:
            row['reason'] = why
        elif not preset:
            row['reason'] = missing
        else:
            row.update(action='deliver', reason=why)
    unknown = sorted(named - found)
    if unknown:
        raise ValueError('No registered project named: ' + ', '.join(unknown))
    return rows


def start_argv(row, *, registry=None, confirm=False, authorize_deliveries=False, device_wait=0):
    """The ``build-manager start`` a fleet row runs: the same command a person would type."""
    argv = [sys.executable, '-m', 'build_manager.cli']
    if registry is not None:
        argv += ['--registry', str(registry)]
    argv += ['start', '--project', row['project_key'], '--preset', row['preset'], '--device-wait', str(device_wait)]
    if confirm:
        argv.append('--confirm')
    if authorize_deliveries:
        argv.append('--authorize-deliveries')
    return argv


def _environment():
    environment = dict(os.environ)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (
        str(SOURCE), str(SOURCE.parent / 'vendor'), environment.get('PYTHONPATH', ''))))
    return environment


def launch(row, argv, cancelled, *, errors=None):
    """Run one project's ``start`` and return (its final JSON record, exit code).

    Its stderr is passed on, each line labelled with the project. Cancelling sends it SIGINT,
    as a Ctrl-C would, so it cancels cooperatively and still saves its result.
    """
    from threading import Thread
    errors = errors or sys.stderr
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               env=_environment(), cwd=row['root'] or None)

    def relay():
        for line in process.stderr:
            errors.write('[' + row['project'] + '] ' + line)
            errors.flush()

    def forward():
        while process.poll() is None:
            if cancelled.wait(1):
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                return
    threads = [Thread(target=relay, daemon=True), Thread(target=forward, daemon=True)]
    for thread in threads:
        thread.start()
    lines = process.stdout.readlines()
    process.wait()
    for thread in threads:
        thread.join(5)
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            return record, process.returncode
    return None, process.returncode


def run_fleet(rows, *, argv_for, cancelled=None, jobs=0, start=launch):
    """Start every ``deliver`` row's run at once (or ``jobs`` at a time) and collect their outcomes.

    Results: [{project, project_key, preset, status, outcome, display_status, display_note, run,
    plan_identity, exit_code, error}], display_status and display_note as the run's summary gives them.
    Cancelling stops the runs not yet started; each started run is cancelled by its own process
    (SIGINT reaches it like a Ctrl-C), which still cleans up and saves its result.
    """
    cancelled = cancelled or Event()
    chosen = [row for row in rows if row['action'] == 'deliver']
    gate = Semaphore(jobs if jobs and jobs > 0 else max(1, len(chosen)))
    lock, results = Lock(), {}

    def one(row):
        facts = dict(project=row['project'], project_key=row['project_key'], preset=row['preset'])
        with gate:
            if cancelled.is_set():
                outcome = dict(facts, status='cancelled', error='Stopped before it started.')
            else:
                try:
                    record, code = start(row, argv_for(row), cancelled)
                except Exception as error:  # one project's failure never stops another
                    outcome = dict(facts, status='failed', error=str(error)[:500])
                else:
                    record = record or {}
                    error = record.get('error') or {}
                    outcome = dict(facts, status=record.get('status') or ('failed' if code else 'unknown'),
                                   exit_code=code, run=record.get('output') or record.get('run') or '',
                                   plan_identity=record.get('plan_identity') or record.get('identity') or '')
                    for key in ('outcome', 'display_status', 'display_note'):
                        if record.get(key):
                            outcome[key] = record[key]
                    if error:
                        outcome['error'] = str(error.get('message') or error)[:500]
        with lock:
            results[row['project_key']] = outcome
    with ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
        for future in [pool.submit(one, row) for row in chosen]:
            future.result()
    return [results[row['project_key']] for row in chosen]


def fleet_status(results):
    """passed only when every run passed; awaiting_review when the rest only wait for approval."""
    statuses = {row['status'] for row in results}
    if not results or statuses == {'passed'}:
        return 'passed'
    if statuses <= {'passed', 'awaiting_review'}:
        return 'awaiting_review'
    if 'cancelled' in statuses and statuses <= {'passed', 'awaiting_review', 'cancelled'}:
        return 'cancelled'
    return 'failed'


def fleet_display(results):
    """fleet_status as a person reads it: passed_partial ("Passed*") when every run that did not
    pass had a build that passed and missed only deliveries (delivery_steps.display).

    fleet_status, and so the exit code, stays failed for those runs.
    """
    status = fleet_status(results)
    shown = {row.get('display_status') or row['status'] for row in results}
    if status == 'failed' and 'passed_partial' in shown and shown <= {'passed', 'passed_partial'}:
        return 'passed_partial'
    return status
