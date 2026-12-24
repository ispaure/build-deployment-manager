# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A bounded record of failed planning and run commands, so a one-off failure keeps its reason.

Each ok:false result of plan, journey, run, resume or start appends one JSON line to
``<configuration>/logs/cli-failures.jsonl``: when, which command and project, the error code
and message, and the run folder when there is one. A run paused for approval is not a failure
and is not kept. When the file passes MAX_BYTES it becomes
``cli-failures.1.jsonl``, replacing the previous one, so the two never hold more than twice
MAX_BYTES. Writing never fails the command.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path

COMMANDS = frozenset({'plan', 'journey', 'run', 'resume', 'start'})
NAME, PREVIOUS = 'cli-failures.jsonl', 'cli-failures.1.jsonl'
MAX_BYTES = 256 * 1024
MAX_MESSAGE = 2000


def log_path(directory=None):
    from .registry import config_directory
    return Path(directory or config_directory()) / 'logs' / NAME


def reason(record):
    """The error message, or for a run that finished failed, what failed."""
    error = record.get('error')
    if isinstance(error, dict) and error.get('message'):
        return str(error['message'])
    if isinstance(error, str) and error:
        return error
    failed = [row for row in record.get('phases') or () if isinstance(row, dict)
              and row.get('status') in {'failed', 'timeout', 'error', 'unknown'}]
    if failed:
        return '; '.join(f"Step {row.get('id')} {row.get('status')}" + (
            f" (exit {row['exit_code']})" if row.get('exit_code') not in (None, 0) else '') for row in failed[:5])
    return f"The run ended {record.get('status')}." if record.get('status') else ''


PAUSED = frozenset({'awaiting_review'})  # waits for approval: not a failure


def project_of(record, args, output):
    """The run's own project ID when its plan says, else what the command named."""
    if output:
        try:
            plan = json.loads((Path(output) / 'plan.json').read_text(encoding='utf-8'))
            if plan['adapter']['project_id']:
                return str(plan['adapter']['project_id'])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return str(getattr(args, 'project', None) or record.get('project') or '')


def keep(record, args=None, directory=None, now=None):
    """Append ``record`` when it is a failed planning or run command; returns the log path or None."""
    try:
        if record.get('ok') or record.get('command') not in COMMANDS:
            return None
        if record.get('status') in PAUSED and not record.get('error'):
            return None
        from .redaction import Redactor
        redact = Redactor()
        error = record.get('error') if isinstance(record.get('error'), dict) else {}
        output = record.get('output') or getattr(args, 'output', None) or ''
        output = str(Path(output).resolve()) if output else ''  # resume takes a path relative to its cwd
        row = dict(at=(now or datetime.now(timezone.utc)).isoformat(), command=record['command'],
                   project=project_of(record, args, output),
                   code=str(error.get('code') or record.get('status') or ''),
                   message=redact(reason(record))[:MAX_MESSAGE], output=redact(str(output)), pid=os.getpid())
        path = log_path(directory)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        line = (json.dumps(row, ensure_ascii=True) + '\n').encode('ascii')
        from commonUtils.persistence.locking import file_lock
        with file_lock(path.with_name('cli-failures.lock'), timeout=2) as acquired:
            if not acquired:
                return None
            try:
                if path.stat().st_size + len(line) > MAX_BYTES:
                    os.replace(path, path.with_name(PREVIOUS))
            except FileNotFoundError:
                pass
            descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(descriptor, line)
            finally:
                os.close(descriptor)
        return path
    except Exception:  # a record that can't be kept never changes the command's outcome
        return None


def read(directory=None, limit=20):
    """The newest ``limit`` kept failures, newest first."""
    rows = []
    for name in (NAME, PREVIOUS):
        try:
            text = (log_path(directory).with_name(name)).read_text(encoding='utf-8')
        except (FileNotFoundError, UnicodeError):
            continue
        for line in reversed(text.splitlines()):
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
            if len(rows) >= limit:
                return rows
    return rows
