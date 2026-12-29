# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""What this Mac is doing now: device transfers and runs, whichever process started them.

Each writer keeps one small JSON file under ``activity/<kind>/`` in the Manager's
folder: a device install writes a ``transfers`` record, the executor and the CLI's
preset preparation write a ``runs`` record. Any window reads them, so work started
from the CLI, another window or an agent shows up the same way.

A record says it is alive by being rewritten every HEARTBEAT seconds. One whose
process is gone, or that stopped beating, reads as ``interrupted``. Recording is
advisory: a failure to write never affects the install or the run.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from threading import Event, Lock, Thread
import time
from uuid import uuid4

OVERRIDE = 'BUILD_MANAGER_ACTIVITY'  # another folder, or "off" to record nothing (the contract suite)
HEARTBEAT = 5
SILENT = 60  # seconds without a beat before a record whose process still exists is given up
KEEP = 200
KEEP_DAYS = 14
TRANSFERS, RUNS, EMULATORS = 'transfers', 'runs', 'emulators'
FINISHED = ('installed', 'failed', 'not_installed', 'cancelled', 'interrupted')
RECORD = re.compile(r'[0-9a-f]{32}\.json')
MAX_BYTES = 65536


def directory(kind, root=None):
    """The folder for one kind of record, or None when recording is off."""
    override = os.environ.get(OVERRIDE, '').strip()
    if root is None and override == 'off':
        return None
    if root is None and override:
        root = override
    if root is None:
        from .registry import config_directory
        root = config_directory() / 'activity'
    return Path(root) / kind


def now():
    return datetime.now(timezone.utc).isoformat()


class Record:
    """One live record. Use as a context manager, or call close()."""

    def __init__(self, kind, *, root=None, **facts):
        self.folder = directory(kind, root)
        self.kind = kind
        self.values = dict(schema=1, id=uuid4().hex, pid=os.getpid(), started_at=now(), **facts)
        self.path = self.folder / (self.values['id'] + '.json') if self.folder else None
        self.lock, self.stopped = Lock(), Event()
        if self.folder:
            prune(kind, root=root)
        self._write()
        if self.folder:
            Thread(target=self._beat, daemon=True).start()

    def _write(self):
        if self.path is None:
            return
        self.values['beat'] = time.time()
        temporary = self.path.with_suffix('.partial')
        try:
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary.write_text(json.dumps(self.values), encoding='utf-8')
            os.replace(temporary, self.path)
        except (OSError, TypeError, ValueError):
            pass

    def _beat(self):
        while not self.stopped.wait(HEARTBEAT):
            with self.lock:
                if not self.stopped.is_set():
                    self._write()

    def update(self, **facts):
        with self.lock:
            self.values.update(facts)
            self._write()

    def close(self, *, keep=False, **facts):
        """Stop beating; keep the finished record for the list, or remove it."""
        with self.lock:
            if self.stopped.is_set():
                return
            self.stopped.set()
            if self.path is not None:
                self.path.with_suffix('.cancel').unlink(missing_ok=True)
            if keep:
                self.values.update(facts, finished_at=now())
                self._write()
            elif self.path is not None:
                try:
                    self.path.unlink()
                except OSError:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def process_exists(pid):
    if os.name == 'nt' or type(pid) is not int or pid <= 0:
        return type(pid) is int and pid > 0  # Windows: the beat alone decides
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def alive(row, *, clock=time.time):
    beat = row.get('beat')
    return (not row.get('finished_at') and isinstance(beat, (int, float)) and clock() - beat < SILENT
            and process_exists(row.get('pid')))


def _rows(kind, root=None):
    folder = directory(kind, root)
    if folder is None or not folder.is_dir():
        return
    for path in folder.iterdir():
        if not RECORD.fullmatch(path.name):
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                continue
            row = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(row, dict) and row.get('schema') == 1:
            yield path, row


def read(kind, *, root=None, clock=time.time):
    """Every record of a kind, newest first. A dead unfinished transfer has state 'interrupted'."""
    rows = []
    for _, row in _rows(kind, root):
        row['live'] = alive(row, clock=clock)
        if not row['live'] and not row.get('finished_at'):
            row['state'] = 'interrupted'
        rows.append(row)
    return sorted(rows, key=lambda row: str(row.get('started_at', '')), reverse=True)


def transfers(*, root=None, runs=()):
    """The transfers to list, newest first.

    A request's own record gives way to the installer's once that has started. ``runs`` are
    installs seen in running runs' reports (run_transfers): a project's own install tool, or
    an older Manager, writes no record of its own.
    """
    rows = read(TRANSFERS, root=root)
    requests = {row['id']: row for row in rows if row.get('request')}
    for row in requests.values():
        row['request'] = row['id']
    replaced = {row.get('parent') for row in rows if row.get('parent')}
    for row in rows:
        request = requests.get(row.get('parent'))
        if request is None:
            continue
        row.update(request=request['id'], run=request.get('run', ''), device_name=request.get('device_name', ''))
        if request.get('finished_at') and row.get('state') != 'installed':
            # The request knows how it ended, also when its installer was stopped.
            row.update(state=request['state'], detail=request.get('detail') or row.get('detail') or '', live=False,
                       finished_at=request['finished_at'])
        elif request.get('live') and row.get('state') == 'interrupted':
            row.update(state='verifying', live=True)
    known = {row.get('operation_id') for row in rows if row.get('operation_id')}
    rows = [row for row in rows if row['id'] not in replaced]
    rows += [row for row in runs if row.get('operation_id') not in known]
    return sorted(rows, key=lambda row: (not row.get('live'), _reversed(row.get('started_at', ''))))


def request_cancel(identifier, *, root=None):
    """Ask the process behind a direct transfer (transfers()['request']) to stop it, wherever it runs."""
    folder = directory(TRANSFERS, root)
    if folder is None or not RECORD.fullmatch(str(identifier) + '.json'):
        raise ValueError('Choose a transfer from the list.')
    row = next((row for row in read(TRANSFERS, root=root) if row['id'] == identifier), None)
    if row is None or not row['live'] or not row.get('request'):
        raise ValueError('This transfer is no longer running, or it belongs to a run. Cancel the run instead.')
    (folder / (identifier + '.cancel')).touch()


class Stop:
    """One transfer's stop signal: its own cancel request, or its whole command being stopped."""

    def __init__(self, record, outer=None):
        self.event, self.ended = Event(), Event()
        self.flag = record.path.with_suffix('.cancel') if record.path else None
        self.outer = outer
        self._look()
        Thread(target=self._watch, daemon=True).start()

    def _look(self):
        if self.outer is not None and self.outer.is_set() or self.flag is not None and self.flag.exists():
            self.event.set()

    def _watch(self):
        while not self.ended.wait(.5) and not self.event.is_set():
            self._look()

    def is_set(self):
        self._look()
        return self.event.is_set()

    def close(self):
        self.ended.set()


def _reversed(text):
    return tuple(-ord(character) for character in str(text))


def run_transfers(rows):
    """Device installs running now according to saved-run rows ({path, status, project, live})."""
    found = []
    for run in rows:
        if run.get('status') != 'running' or run.get('live') is False:
            continue
        folder = Path(run['path']).parent
        try:
            plan = json.loads((folder / 'plan.json').read_text(encoding='utf-8'))
            report = json.loads(Path(run['path']).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        steps = {row.get('id'): row for row in report.get('phases', []) if row.get('status') == 'running'}
        for phase in plan.get('phases', []):
            argv, row = [str(value) for value in phase.get('argv', [])], steps.get(phase.get('id'))
            if row is None or phase.get('effect') != 'deploy' or '--device' not in argv[:-1]:
                continue
            wait = row.get('device_wait') or {}
            package = argv[argv.index('--package') + 1] if '--package' in argv[:-1] else ''
            found.append(dict(id=str(row.get('operation_id') or phase['id']), live=True, started_at=row.get('started_at', ''),
                              operation_id=str(row.get('operation_id') or ''), device=argv[argv.index('--device') + 1],
                              state='waiting' if wait else 'copying', detail=str(wait.get('action') or ''),
                              package=Path(package).name, size=0, app='', project=str(report.get('project') or ''),
                              version='', build='', run=str(folder), label=str(phase.get('label') or '')))
    return found


def run_alive(result_path):
    """Whether some process still controls a run recorded as running: its supervisor lock is held."""
    from commonUtils.persistence.locking import file_lock
    path = Path(result_path).parent / 'supervisor.lock'
    if not path.is_file():
        return True  # no evidence either way: believe the report
    try:
        with file_lock(path, timeout=0) as free:
            return not free
    except OSError:
        return True


def live_runs(*, root=None):
    """Runs executing or being prepared now, on any project."""
    return [row for row in read(RUNS, root=root) if row['live']]


def prune(kind, *, root=None, clock=time.time):
    """Drop the oldest finished transfers, and run records whose process is gone."""
    rows = [(path, row) for path, row in _rows(kind, root) if not alive(row, clock=clock)]
    rows.sort(key=lambda pair: pair[1].get('beat') or 0, reverse=True)
    for index, (path, row) in enumerate(rows):
        old = clock() - (row.get('beat') or 0) > KEEP_DAYS * 86400
        if kind != TRANSFERS or old or index >= KEEP:
            try:
                path.unlink()
                path.with_suffix('.cancel').unlink(missing_ok=True)
            except OSError:
                pass


def clear_finished(*, root=None):
    """Remove finished and interrupted transfers from the list; receipts and runs are untouched."""
    for path, row in _rows(TRANSFERS, root):
        if not alive(row):
            try:
                path.unlink()
            except OSError:
                pass


def busy(device, app, *, root=None):
    """The live transfer of this app to this device, or None."""
    return next((row for row in read(TRANSFERS, root=root) if row['live'] and row.get('device') == device
                 and app and row.get('app') == app), None)
