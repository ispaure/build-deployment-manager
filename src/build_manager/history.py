# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Read-only bounded project-owned run discovery; never executes retained plans."""
import json
import math
from pathlib import Path

from .models import Plan
from .retention import linked

MAX_RESULT_BYTES = 32 * 1024 * 1024
STATUSES = {'queued', 'running', 'passed', 'failed', 'cancelled', 'awaiting_review', 'unknown'}


def valid_seconds(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value) and value >= 0)


def read_report(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_RESULT_BYTES + 1)
    if len(raw) > MAX_RESULT_BYTES:
        raise ValueError('Result report is too large.')
    try:
        report = json.loads(raw)
    except RecursionError as error:
        raise ValueError('Result report is nested too deeply.') from error
    if (not isinstance(report, dict) or report.get('schema') != 1
            or not isinstance(report.get('status'), str) or report['status'] not in STATUSES
            or not isinstance(report.get('phases'), list)):
        raise ValueError('Invalid result report.')
    seconds = report.get('seconds')
    if (not isinstance(report.get('holds', []), list)
            or any(not isinstance(path, str) for path in report.get('holds', []))):
        raise ValueError('Invalid workflow holds.')
    if 'retirement' in report and (not isinstance(report['retirement'], dict)
            or any(not isinstance(report['retirement'].get(key), str) for key in ('at', 'reason'))):
        raise ValueError('Invalid workflow retirement.')
    if seconds is not None and not valid_seconds(seconds):
        raise ValueError('Invalid run duration.')
    for row in report['phases']:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not isinstance(row.get('status'), str):
            raise ValueError('Invalid result step.')
        from .infrastructure_recovery import validate_result_recovery
        validate_result_recovery(row)
        if row.get('seconds') is not None and not valid_seconds(row['seconds']):
            raise ValueError('Invalid step duration.')
        if not isinstance(row.get('tests', []), list) or not isinstance(row.get('artifacts', []), list):
            raise ValueError('Invalid step evidence.')
        for case in row.get('tests', []):
            if (not isinstance(case, dict) or any(not isinstance(case.get(key), str)
                    for key in ('name', 'classname', 'suite', 'message'))
                    or not isinstance(case.get('status'), str) or case['status'] not in {'passed', 'failed', 'error', 'skipped'}
                    or case.get('seconds') is not None and not valid_seconds(case['seconds'])):
                raise ValueError('Invalid test case.')
        for artifact in row.get('artifacts', []):
            if not isinstance(artifact, dict) or any(not isinstance(artifact.get(key), str) for key in ('path', 'sha256')):
                raise ValueError('Invalid artifact evidence.')
    return report


# Parsed summary rows keyed by result path, reused while the file's stat signature
# is unchanged. Reports are replaced atomically, so any rewrite changes the inode
# or timestamps. Home re-lists every project's runs every few seconds while live.
_SUMMARY_CACHE = {}
_SUMMARY_CACHE_LIMIT = 4096


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _summary_row(path, signature):
    cached = _SUMMARY_CACHE.get(path)
    if cached is not None and cached[0] == signature:
        return dict(cached[1])
    report = read_report(path)
    row = dict(path=str(path), started_at=str(report.get('started_at', '')),
               operation=str(report.get('operation', '')), status=report['status'],
               seconds=report.get('seconds'), retired=bool(report.get('retirement')),
               holds=len(report.get('holds', [])),
               preset=report['preset'] if isinstance(report.get('preset'), str) else '')
    source = report.get('source')
    if isinstance(source, dict) and isinstance(source.get('commit'), str) and source['commit']:
        row.update(commit=source['commit'], dirty=bool(source.get('dirty')))
    row.update(progress(report, path.parent))
    if len(_SUMMARY_CACHE) >= _SUMMARY_CACHE_LIMIT:
        _SUMMARY_CACHE.clear()
    _SUMMARY_CACHE[path] = (signature, dict(row))
    return row


def saved_row(path):
    """One run's summary row, or None when its report cannot be read."""
    try:
        return _summary_row(Path(path), _signature(Path(path).stat()))
    except (OSError, ValueError):
        return None


def _saved_plan(directory):
    try:
        plan = json.loads((Path(directory) / 'plan.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return None
    return plan if isinstance(plan, dict) else None


def progress(report, directory):
    """What Home shows of a run beyond its status: the project, the steps running now with
    their labels and start times, and for a failed run the step and a short reason.

    A failed run also gets ``build_passed``, ``display_status`` and ``display_note``
    (delivery_steps.display) from its plan, and its pending installs and outcome, read from
    the plan when the report predates them."""
    facts = dict(project=str(report.get('project', '')))
    phases = [row for row in report.get('phases', []) if isinstance(row, dict)]
    if report['status'] in {'running', 'queued'}:
        labels = {}
        try:
            plan = json.loads((Path(directory) / 'plan.json').read_text(encoding='utf-8'))
            labels = {phase['id']: str(phase.get('label') or '') for phase in plan.get('phases', [])
                      if isinstance(phase, dict) and isinstance(phase.get('id'), str)}
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        facts['steps'] = [dict(id=row['id'], label=labels.get(row['id'], ''), status=row['status'],
                               started_at=str(row.get('started_at') or ''),
                               **({'device_wait': row['device_wait']} if isinstance(row.get('device_wait'), dict) else {}))
                          for row in phases if row['status'] in {'running', 'retrying'}]
    elif report['status'] == 'failed':
        failed = next((row for row in phases if row['status'] in {'failed', 'timeout', 'error'}), None)
        failed = failed or {}
        # error is a message, so its first line; summary is the log's tail, so its last.
        lines = [line.strip() for line in str(failed.get('error') or report.get('error') or '').splitlines() if line.strip()]
        tail = [line.strip() for line in str(failed.get('summary') or '').splitlines() if line.strip()]
        facts.update(failed_step=str(failed.get('id', '')),
                     error=(lines[0] if lines else tail[-1] if tail else '')[:300])
        plan = _saved_plan(directory)
        pending, outcome = report.get('pending_installs'), str(report.get('outcome') or '')
        if not isinstance(pending, list):
            pending = None
            if plan is not None:  # saved before reports recorded them (pending_installs.record)
                from .pending_installs import outcome as pending_outcome, run_pending
                try:
                    pending = run_pending(plan, phases)
                    outcome = pending_outcome(plan, phases, 'failed', pending)
                except (TypeError, KeyError, AttributeError, ValueError):
                    pending = None
        if pending:
            # The build passed, but these devices were locked or away (pending_installs).
            facts['pending_installs'] = [str(entry.get('label') or entry.get('device') or '')[:100]
                                         for entry in pending if isinstance(entry, dict)][:20]
            if outcome:
                facts['outcome'] = outcome
        if plan is not None:
            from .delivery_steps import display
            try:
                shown = display(plan, phases, 'failed', pending)
            except (TypeError, KeyError, AttributeError, ValueError):
                shown = {}
            if shown:
                facts.update(shown, display_note=shown['display_note'][:300])
    return facts


def recent_runs(directory, limit=100, cancelled=lambda: False, *, extra_directories=(), plan_required=()):
    """Summarize up to ``limit`` saved runs, newest first, from ``*/result.json`` one level down.

    In ``plan_required`` folders (evidence written by other tools) a folder is a
    run only when it also holds the Manager's ``plan.json``.
    """
    plan_required = set(map(Path, plan_required))
    rows = []
    paths = {}
    signatures = {}
    # One level only: no snapshot/build/cache traversal and no adapter invocation.
    for root in map(Path, (directory, *extra_directories)):
        if cancelled():
            return rows
        if not root.is_dir() or linked(root):
            continue
        for path in root.glob('*/result.json'):
            if cancelled():
                return rows
            try:
                if (root in plan_required and not (path.parent / 'plan.json').is_file()):
                    continue
                if not linked(path.parent) and not linked(path) and path.is_file():
                    info = path.stat()
                    paths[path], signatures[path] = info.st_mtime_ns, _signature(info)
            except OSError:
                continue
    for path in sorted(paths, key=lambda path: (-paths[path], str(path)))[:limit]:
        if cancelled():
            break
        try:
            rows.append(_summary_row(path, signatures[path]))
        except (OSError, ValueError):
            rows.append(dict(path=str(path), status='unreadable', operation=path.parent.name))
    return rows


def load_run(path):
    path = Path(path)
    report = read_report(path)
    plan = Plan.load(path.parent / 'plan.json')
    if report.get('plan_identity') != plan.identity:
        raise ValueError('Retained plan and result identity disagree.')
    names = [row['id'] for row in report['phases']]
    if len(names) != len(set(names)) or set(names) - {phase.id for phase in plan.phases}:
        raise ValueError('Retained result steps disagree with the plan.')
    return plan, report
