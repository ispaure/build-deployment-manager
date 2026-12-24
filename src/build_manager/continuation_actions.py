# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Headless continuation choices; guidance never authorizes or executes work."""
from dataclasses import dataclass
from pathlib import Path

from .workflows import EXTERNAL


@dataclass(frozen=True)
class ContinuationSelection:
    steps: tuple[str, ...] | None
    retry_failed: bool = True


def continuation_label(report):
    rows = report['phases']
    pending = [row for row in rows if row['status'] == 'awaiting_review']
    failed = any(row['status'] in {'failed', 'skipped', 'cancelled', 'timeout', 'interrupted'} for row in rows)
    if report['status'] == 'unknown':
        return 'Continue independent steps…'
    if pending and failed:
        return 'Continue ready delivery…'
    if any(row.get('effect') == 'dispatch' for row in pending):
        return 'Review and start GitHub checks…'
    if pending:
        return 'Review and continue delivery…'
    return 'Retry unfinished steps…'


def reconciliation_text(steps):
    names = ', '.join(steps)
    return ('These installs stopped without a known outcome: ' + names + '.\n\n'
            'The Manager will read each device first. An install counts as done only when the new app '
            'replaced the earlier copy; otherwise it is installed again, which keeps the app\'s data.')


def _reconcilable(output, unknown):
    if not unknown:
        return []
    try:
        from .models import Plan
        from .reconcilers import reconcilable
        return reconcilable(Plan.load(Path(output) / 'plan.json'), unknown)
    except (OSError, ValueError):
        return []


def retire_argv(report, output):
    """The command that closes a stopped run without going on: it releases holds and keeps evidence."""
    import json
    project = ''
    try:  # the plan's project ID names the registration exactly; its display name may not
        project = str(json.loads((Path(output) / 'plan.json').read_text(encoding='utf-8'))['adapter']['project_id'])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    project = project or str(report.get('project') or '')
    argv = ['build-manager', 'storage'] + (['--project', project] if project else [])
    return argv + ['--retire-workflow', str(Path(output).resolve()), '--confirm']


def continuation_guidance(report, output):
    rows = report['phases']
    completed = [row['id'] for row in rows
                 if row['status'] == 'passed' and row.get('effect') in EXTERNAL]
    pending = [row['id'] for row in rows if row['status'] == 'awaiting_review']
    failed = [row['id'] for row in rows
              if row['status'] in {'failed', 'skipped', 'cancelled', 'timeout', 'interrupted'}]
    unknown = [row['id'] for row in rows if row['status'] == 'unknown']
    actions = []
    if not report.get('retirement') and report['status'] not in {'queued', 'running'}:
        output = str(Path(output).resolve())
        if pending:
            actions.append(dict(id='review', label='Inspect prepared files and pending delivery',
                                argv=['build-manager', 'review', output]))
            argv = ['build-manager', 'resume', output, '--no-retry-failed', '--confirm']
            if report.get('plan_identity'):
                argv += ['--expect-identity', report['plan_identity']]
            for step in pending:
                argv += ['--approve-step', step]
            actions.append(dict(id='continue-ready',
                label='Authorize named pending actions; preserve failed checks and blocked steps', argv=argv))
            actions.append(dict(id='retire', label='Close the run without delivering; release its holds, keep its evidence',
                                argv=retire_argv(report, output)))
        if failed:
            actions.append(dict(id='retry-failed', label='Retry failed checks and their blocked steps',
                                argv=['build-manager', 'resume', output]))
        checked = _reconcilable(output, unknown)
        if checked and len(checked) == len(unknown):
            actions.append(dict(id='reconcile', label='Check unknown device installs, then install again where unproven',
                                argv=['build-manager', 'resume', output, '--reconcile', '--confirm']))
    return dict(completed_actions=completed, pending_actions=pending, failed_steps=failed,
                unknown_steps=unknown, next_actions=actions,
                warning=('Unknown external outcomes require reconciliation and are never repeated automatically.'
                         + (' Device installs can be checked with resume --reconcile.' if _reconcilable(output, unknown) else ''))
                        if unknown else '')
