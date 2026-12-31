# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Device installs a run could not do because the device was locked, asleep or away.

A run whose build passed may still find a device it was to install on unreachable, or locked
past the wait it allows. Nothing was installed there, and that says nothing about the build. The
run then records each such install in ``pending_installs``, and ``outcome`` install_pending when
those installs are all that fell short, so the result keeps saying the build passed.

``build-manager install-pending`` finishes them later: for each device, the newest delivery
decides, and a pending one is installed with an explicit retry of that step (device_retry), so it
installs exactly the package the confirmed plan named, verified again, and never opens the app.
With ``--watch`` it stays and installs each one as its device comes back unlocked.

An install is pending when:
- it ran and its tool proved nothing was installed (``not_performed``, or the Manager's own
  installer exiting NOT_INSTALLED), or
- it never ran because its connection step found the device unreachable (UNAVAILABLE) or timed
  out, while everything else it needs passed,
and every step short of delivery passed (device_inventory._settled_builds).
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time

UNAVAILABLE = 75  # device_install: the device is not reachable
NOT_INSTALLED = 76  # device_install: it stayed locked or away and nothing was installed
INSTALLER = ('build_manager.device_install', 'install')
OUTCOME = 'install_pending'


def _argument(argv, name):
    argv = [str(value) for value in argv]
    return argv[argv.index(name) + 1] if name in argv[:-1] else ''


def proves_nothing_installed(phase, row):
    """Whether a failed device step's own tool proved the device took nothing.

    The Manager's installer exits NOT_INSTALLED only after removing its attempt record, so a
    plan that did not declare the code (not_performed_exit_codes) is still read that way.
    """
    from .step_slots import tool
    return (row.get('exit_code') == NOT_INSTALLED and phase.kind == 'device' and phase.effect == 'deploy'
            and tool(phase.argv) == INSTALLER)


def _data(plan):
    return plan.data() if hasattr(plan, 'data') else plan


def _effect(phase, plan):
    effect = phase.get('effect', 'inherit')
    return plan.get('effect') if effect == 'inherit' else effect


def _unreachable(phase, row):
    """A connection step that found its device away, rather than failing for another reason."""
    return (phase.get('kind') == 'connection' and row is not None
            and (row.get('status') == 'timeout' or row.get('status') == 'failed' and row.get('exit_code') == UNAVAILABLE))


def _device_install(phase, plan):
    argv = phase.get('argv') or ()
    return _effect(phase, plan) == 'deploy' and phase.get('kind') == 'device' and bool(_argument(argv, '--device'))


def _platform(argv):
    """ios, tvos or android: the word after the installer's action."""
    index = argv.index('-m') if '-m' in argv else -1
    words = argv[index + 3:index + 4] if index >= 0 else []
    return words[0] if words and words[0] in ('ios', 'tvos', 'android') else ''


def run_pending(plan, rows):
    """The pending installs of one run: [{step, device, platform, label, reason, action, blocked_by}].

    ``plan`` is a Plan or its saved data, ``rows`` the run's step records.
    """
    from .device_inventory import _settled_builds
    plan = _data(plan)
    rows = list(rows)
    if not _settled_builds(plan, dict(phases=rows)):
        return []
    phases = {phase.get('id'): phase for phase in plan.get('phases', [])}
    states = {row.get('id'): row for row in rows}
    found = []
    for phase in plan.get('phases', []):
        row = states.get(phase.get('id'))
        if row is None or not _device_install(phase, plan):
            continue
        argv = [str(value) for value in phase.get('argv') or ()]
        notice = row.get('device_notice') if isinstance(row.get('device_notice'), dict) else {}
        status, blocked = row.get('status'), []
        from .step_slots import tool
        own = tool(argv) == INSTALLER
        if status == 'failed' and row.get('not_performed'):
            pass
        elif status == 'unknown' and own and row.get('exit_code') == NOT_INSTALLED:
            pass  # recorded before the executor read that exit code as proof
        elif status == 'skipped':
            blocked = [name for name in phase.get('dependencies') or ()
                       if (states.get(name) or {}).get('status') != 'passed']
            if not blocked or not all(_unreachable(phases.get(name) or {}, states.get(name)) for name in blocked):
                continue
        else:
            continue
        label = str(phase.get('label') or '')
        device = _argument(argv, '--device')
        found.append(dict(step=phase['id'], device=device, platform=_platform(argv) if own else '',
                          label=str(notice.get('device') or label.removeprefix('Install on ') or device),
                          reason=str(notice.get('reason') or 'unreachable'),
                          action=str(notice.get('action') or ''), blocked_by=blocked))
    return found


def outcome(plan, rows, status, pending=None):
    """install_pending when a failed run fell short only by its pending installs; '' otherwise."""
    pending = run_pending(plan, rows) if pending is None else pending
    if status != 'failed' or not pending:
        return ''
    named = {entry['step'] for entry in pending} | {name for entry in pending for name in entry['blocked_by']}
    short = [row for row in rows if row.get('required', True) and row.get('status') != 'passed']
    return OUTCOME if all(row.get('id') in named for row in short) else ''


def record(plan, report):
    """Put the run's pending installs and outcome on its report (or take stale ones off on resume)."""
    report.pop('pending_installs', None)
    report.pop('outcome', None)
    pending = run_pending(plan, report.get('phases', ()))
    if pending:
        report['pending_installs'] = pending
        if outcome(plan, report['phases'], report.get('status'), pending):
            report['outcome'] = OUTCOME
    return pending


def summary(report, run_directory):
    """(pending installs with next actions, outcome) for a run's compact status.

    Runs saved before the report recorded them are read from their plan.
    """
    if report.get('retirement') or report.get('status') in {'queued', 'running'}:
        return [], ''
    pending, result = report.get('pending_installs'), report.get('outcome') or ''
    if not isinstance(pending, list):
        try:
            plan = json.loads((Path(run_directory) / 'plan.json').read_text(encoding='utf-8'))
            pending = run_pending(plan, report.get('phases', ()))
            result = outcome(plan, report.get('phases', ()), report.get('status'), pending)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pending = []
    rows = []
    for entry in pending:
        if not isinstance(entry, dict) or not entry.get('device'):
            continue
        rows.append(dict(entry, next_actions=[dict(
            id='install-pending', label='Install it once ' + str(entry.get('label') or entry['device']) + ' is unlocked',
            argv=['build-manager', 'install-pending', '--device', entry['device'], '--confirm']), dict(
            id='install-pending-watch', label='Install it when the device comes back, waiting up to an hour',
            argv=['build-manager', 'install-pending', '--device', entry['device'], '--confirm', '--watch'])]))
    return rows, result


# Finding and finishing them ------------------------------------------------------------------

def _read(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _moment(value):
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.astimezone()


def _ran(row):
    """Whether a device install step got as far as the device (passed, failed or unknown)."""
    return bool(row) and row.get('status') in {'passed', 'failed', 'unknown', 'timeout'} and (
        row.get('launch_state') == 'started' or row.get('status') == 'passed')


def find(registry, *, device=None, project=None, hours=72, limit=50, now=None):
    """Pending installs across registered projects, newest delivery per (project, device) first.

    For each device, the project's newest run that reached it decides: once a later run
    installed there (or tried and failed for another reason), an older pending install is
    superseded. Only runs from the last ``hours`` count. Returns [{project, project_key, run,
    started_at, step, device, label, platform, reason, action}].
    """
    from .bridge import ProjectBridge
    from .history import recent_runs
    from .test_storage import run_listing
    now = now or datetime.now(timezone.utc)
    oldest = now - timedelta(hours=hours)
    projects = registry.read()['projects']
    found = []
    for key, entry in projects.items():
        if project is not None and key != project:
            continue
        try:
            primary, extras, plan_required = run_listing(ProjectBridge(registry, key))
            runs = recent_runs(primary, limit, extra_directories=extras, plan_required=plan_required) if primary else []
        except Exception:  # a moved or broken checkout only hides its own runs
            continue
        decided = set()
        for row in runs:  # newest first
            if not row.get('path') or row.get('retired') or row.get('status') in {'running', 'queued', 'unreadable'}:
                continue
            started = _moment(row.get('started_at'))
            if started is None or started < oldest:
                continue
            folder = Path(row['path']).parent
            plan, report = _read(folder / 'plan.json'), _read(row['path'])
            if not plan or not report:
                continue
            states = {step.get('id'): step for step in report.get('phases', []) if isinstance(step, dict)}
            pending = {entry['step']: entry for entry in run_pending(plan, list(states.values()))}
            for phase in plan.get('phases', []):
                if not _device_install(phase, plan):
                    continue
                target = _argument(phase.get('argv') or (), '--device')
                if (key, target) in decided:
                    continue
                if phase.get('id') in pending:
                    decided.add((key, target))
                    if device is None or target == device:
                        found.append(dict(pending[phase['id']], project=entry.get('name') or key, project_key=key,
                                          run=str(folder), started_at=str(row.get('started_at') or '')))
                elif _ran(states.get(phase.get('id'))):
                    decided.add((key, target))
    return found


def device_ready(platform, device):
    """Whether a device looks able to take an install now: reachable and unlocked. Only reads its state."""
    from . import device_install
    try:
        if platform == 'android':
            device_install.android_ready(device)
            return True
        if platform == 'tvos':
            device_install.tvos_ready(device)
            return True
        return device_install.ios_lock_check(device)[0] == device_install.READY
    except (OSError, ValueError, RuntimeError, device_install.DeviceUnavailable):
        return False


def _ready(entry):
    return device_ready(entry.get('platform') or 'ios', entry['device'])


def retry_plan(entry):
    """The explicit retry of a pending install: same package and receipt rules, never opening the app."""
    from dataclasses import replace
    from .device_retry import prepare
    plan = prepare(entry['run'], entry['step'], authorized=True)
    phases = tuple(replace(phase, argv=tuple(value for value in phase.argv if value != '--open'))
                   if phase.effect == 'deploy' else phase for phase in plan.phases)
    return replace(plan, phases=phases, operation='Install pending build',
                   settings=dict(plan.settings, pending_install=True))


def install(registry, entries, *, cancelled=None, event=None, run=None):
    """Install each pending entry with its own explicit retry run; returns one result per entry.

    A result's status is installed, pending (the device was still away or locked: still pending)
    or failed, with the retry run it made.
    """
    from threading import Event
    from .api import run_plan
    from .bridge import ProjectBridge
    from .device_retry import not_installed
    from .test_storage import prepare_writer, run_name
    run, cancelled = run or run_plan, cancelled or Event()
    results = []
    for entry in entries:
        facts = {key: entry.get(key) for key in ('project', 'run', 'step', 'device', 'label')}
        if cancelled.is_set():
            results.append(dict(facts, status='cancelled', detail='Stopped before it started.', retry_run=''))
            continue
        output = None
        try:
            plan = retry_plan(entry)
            bridge = ProjectBridge(registry, entry['project_key'])
            output = prepare_writer(bridge.root, bridge.checked_results_directory()) / run_name(plan.operation)
            report = run(plan, output, confirmed=True, cancelled=cancelled, event=event)
            rows = {row['id']: row for row in report.get('phases', [])}
            row = rows.get(entry['step'], {})
            if report.get('status') == 'passed':
                status, detail = 'installed', ''
            elif not_installed(row) or report.get('outcome') == OUTCOME:
                notice = row.get('device_notice') if isinstance(row.get('device_notice'), dict) else {}
                status, detail = 'pending', str(notice.get('action') or row.get('summary') or 'The device was still away.')
            else:
                from .latest_install import run_failure
                status, detail = ('cancelled' if report.get('status') == 'cancelled' else 'failed'), run_failure(report)
        except Exception as error:  # one device's problem never stops the next
            status, detail = 'failed', str(error)[:500]
        results.append(dict(facts, status=status, detail=detail[-500:], retry_run=str(output) if output else ''))
    return results


def outcome_status(results):
    if any(row['status'] == 'failed' for row in results):
        return 'failed'
    if any(row['status'] == 'cancelled' for row in results):
        return 'cancelled'
    return 'pending' if any(row['status'] == 'pending' for row in results) else 'passed'


def finish(registry, *, device=None, project=None, hours=72, watch=False, watch_minutes=60, poll_seconds=60,
           cancelled=None, event=None, run=None, ready=None, clock=time.monotonic, backoff_seconds=900):
    """``build-manager install-pending --confirm``: install the pending builds, now or as devices return.

    Without ``watch``, every pending install is tried once now (its own wait for an unlock is the
    CLI's --device-wait). With ``watch``, the process stays for up to ``watch_minutes``: each
    pass installs the pending builds whose device is reachable and unlocked, and a device that
    stayed away is tried again only after ``backoff_seconds``.
    """
    from threading import Event
    cancelled = cancelled or Event()
    ready = ready or _ready
    results, deadline, tried = [], clock() + watch_minutes * 60, {}
    while True:
        entries = find(registry, device=device, project=project, hours=hours)
        if watch:
            now = clock()
            entries = [entry for entry in entries if now >= tried.get((entry['project_key'], entry['device']), 0)
                       and ready(entry)]
        done = install(registry, entries, cancelled=cancelled, event=event, run=run)
        for entry, row in zip(entries, done):
            tried[(entry['project_key'], entry['device'])] = clock() + backoff_seconds
            results.append(row)
        if not watch or cancelled.is_set():
            break
        left = find(registry, device=device, project=project, hours=hours)
        if not left or clock() + poll_seconds > deadline:
            break
        cancelled.wait(poll_seconds)
        if cancelled.is_set():
            break
    still = find(registry, device=device, project=project, hours=hours)
    return dict(status='cancelled' if cancelled.is_set() and not results else outcome_status(results) if results
                else 'pending' if still else 'passed',
                results=results, pending=[{key: entry.get(key) for key in (
                    'project', 'run', 'step', 'device', 'label', 'reason', 'action')} for entry in still])
