# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Retained, cancellable verification with no widget or adapter access."""
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from PySide6.QtCore import QRunnable


@dataclass(frozen=True)
class VerifiedContinuation:
    path: Path
    plan: object
    report: dict
    steps: tuple
    approvals: tuple
    engine_change: object = None
    reconcile: tuple = ()  # Unknown steps the Manager checks before continuing (see reconcilers).
    reconcile_required: bool = False  # Nothing else can run without checking them.


class VerifyContinuationTask(QRunnable):
    def __init__(self, path, descriptor, checkout, revision, results):
        super().__init__()
        self.path = Path(path)
        self.descriptor, self.checkout = dict(descriptor), str(checkout)
        self.revision, self.results = revision, results
        self.cancelled, self.done = Event(), Event()

    def run(self):
        from .history import load_run
        from .workflows import recover_phase_records, approve, transitive_dependency_ids
        from commonUtils.runtime.operations import check_cancelled
        try:
            check_cancelled(self.cancelled.is_set)
            plan, report = load_run(self.path)
            if self.descriptor and plan.project != self.descriptor['name']:
                raise ValueError('This run belongs to a different selected project.')
            if self.descriptor and plan.adapter and (
                    plan.adapter.get('project_id') != self.descriptor['project_id']
                    or plan.adapter.get('checkout') != self.checkout):
                raise ValueError('This run belongs to a different registered checkout.')
            recovered = recover_phase_records(plan, report, cancelled=self.cancelled.is_set, preserve_unknown=True)
            states = {row['id']: row['status'] for row in recovered}
            unknown = {key for key, status in states.items() if status == 'unknown'}
            independent = [phase for phase in plan.phases
                           if states.get(phase.id) not in {'passed', 'unknown'}
                           and (phase.always or not transitive_dependency_ids(plan, phase.id).intersection(unknown))]
            from .reconcilers import reconcilable
            checked = tuple(reconcilable(plan, sorted(unknown)))
            if unknown and not independent and len(checked) != len(unknown):
                raise ValueError('Uncertain effects require reconciliation; no independent steps remain to continue.')
            steps = tuple(row['id'] for row in report['phases'] if row['status'] == 'awaiting_review')
            approvals = tuple(approve(plan, step, report, cancelled=self.cancelled.is_set) for step in steps)
            check_cancelled(self.cancelled.is_set)
            from .identity import capture_engine_source_identity, engine_review
            change = engine_review(report.get('engine'), capture_engine_source_identity())
            value = VerifiedContinuation(self.path, plan, report, steps, approvals, change, checked,
                                         bool(checked) and not independent)
            self.results.put((self.revision, value, None))
        except Exception as error:
            from .preparation_ui import failure_text
            self.results.put((self.revision, None, failure_text(error)))
        finally:
            self.done.set()
