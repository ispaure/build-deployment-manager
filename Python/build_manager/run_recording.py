# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Private run report persistence and attempt timing, without scheduling policy."""
from datetime import datetime, timezone
import os
import time
from typing import Any, TypedDict

from .history import valid_seconds
from .profiles import save_json
from .redaction import Redactor


class RunReport(TypedDict, total=False):
    status: str
    phases: list[dict[str, Any]]
    seconds: float
    attempt_seconds: float
    attempts: list[dict[str, Any]]
    started_at: str
    finished_at: str
    error: str


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def sanitized_report(value, redact):
    if isinstance(value, str):
        # Report values are independent strings, not consecutive PEM lines.
        redact.private_key = False
        return redact(value)
    if isinstance(value, dict):
        return {key: sanitized_report(item, redact) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [sanitized_report(item, redact) for item in value]
    return value


ARTIFACT_INDEX = 'index.json'


def artifact_index(report):
    """Each retained artifact's declared name, step and stored file, for scripts and docs.

    ``by_name`` maps a declared name to its stored file when only one step produced it.
    """
    from pathlib import PurePath
    rows, names = [], {}
    for phase in report.get('phases') or ():
        for artifact in phase.get('artifacts') or ():
            if not isinstance(artifact, dict) or not isinstance(artifact.get('path'), str):
                continue
            name = artifact.get('name') or PurePath(artifact.get('original_path') or artifact['path']).name
            file = PurePath(artifact['path']).name
            rows.append(dict(step=phase.get('id'), name=name, file=file, kind=artifact.get('kind', 'file'),
                             sha256=artifact.get('sha256')))
            names.setdefault(name, set()).add(file)
    return dict(schema=1, artifacts=rows,
                by_name={name: next(iter(files)) for name, files in sorted(names.items()) if len(files) == 1})


class RunRecorder:
    def __init__(self, output, report: RunReport, secret_environment, *, resume=False,
                 clock=time.monotonic):
        self.output, self.report = output, report
        self.secret_environment = secret_environment
        self.clock = clock
        self.attempt_started_monotonic = clock()
        self.previous_seconds = report.get('seconds', 0) if resume else 0
        if not valid_seconds(self.previous_seconds) or not isinstance(report.get('attempts', []), list):
            raise ValueError('Retained run timing is invalid; preserve and inspect a new run.')
        self.attempt_started_at = timestamp()

    def save(self):
        redact = Redactor(os.environ.get(name) for name in self.secret_environment)
        report = sanitized_report(self.report, redact)
        save_json(self.output / 'result.json', report)
        index = artifact_index(report)
        if index['artifacts']:
            save_json(self.output / 'artifacts' / ARTIFACT_INDEX, index)

    def record_attempt_completion(self, *, retry_failed=True):
        elapsed = self.clock() - self.attempt_started_monotonic
        self.report.update(finished_at=timestamp(), attempt_seconds=elapsed,
                           seconds=self.previous_seconds + elapsed)
        attempt = dict(started_at=self.attempt_started_at, finished_at=self.report['finished_at'],
                       seconds=elapsed, status=self.report['status'])
        if not retry_failed:
            attempt['retry_failed'] = False
        if self.report.get('error'):
            attempt['error'] = self.report['error']
        self.report.setdefault('attempts', []).append(attempt)
