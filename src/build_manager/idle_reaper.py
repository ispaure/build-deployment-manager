# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Shut down booted simulators, and the Manager's own VMs (vm_reaper), that nothing has used for a while.

A pass lists the booted simulators and asks, for each, whether anything holds it: a lease on a
shared-pool simulator (its lease lock is held), or a host-side client whose command line names
its UDID, such as xcodebuild, simctl, lldb or idb. A ``simctl spawn`` counts only while it is
younger than the timeout, so a forgotten ``notifyutil -w`` does not pin a device for days. A
device nothing holds starts an idle clock, kept in ``resources/reaper-state.json``; once that
passes its kind's timeout, the device is shut down and the shutdown logged with its reason in
``resources/reaper.log``. Unowned and Xcode-default simulators are left alone while
Simulator.app is open, since someone may be looking at one.

Passes run from ``build-manager reap`` and, at most every ``PASS_SECONDS``, when a run or a
``slot`` job starts, so nothing needs a daemon. ``BUILD_MANAGER_REAPER=off`` disables the
automatic passes (the test runner sets it).
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .profiles import load_profile, save_profile

ENVIRONMENT = 'BUILD_MANAGER_REAPER'
STATE = 'reaper-state.json'
LOG = 'reaper.log'
PASS_SECONDS = 300
DEFAULTS = dict(enabled=True, dry_run=False, shared_minutes=10, recorded_minutes=30, unowned_minutes=60, vm_minutes=30,
                never=[])
# Host-side programs that use a simulator while their command line names its UDID.
CLIENTS = frozenset({'xcodebuild', 'simctl', 'xcrun', 'lldb', 'lldb-rpc-server', 'debugserver', 'idb',
                     'idb_companion', 'appium', 'maestro', 'detox', 'fastlane', 'xctrace', 'instruments'})


def validate(values):
    if not isinstance(values, dict) or set(values) - set(DEFAULTS):
        raise ValueError('Reaper settings are ' + ', '.join(DEFAULTS) + '.')
    merged = {**DEFAULTS, **values}
    if (type(merged['enabled']) is not bool or type(merged['dry_run']) is not bool
            or any(type(merged[key]) not in (int, float) or not 1 <= merged[key] <= 10080
                   for key in ('shared_minutes', 'recorded_minutes', 'unowned_minutes', 'vm_minutes'))
            or not isinstance(merged['never'], list) or any(not isinstance(item, str) or not item
                                                            for item in merged['never'])):
        raise ValueError('Reaper settings need enabled and dry_run true or false, idle minutes 1–10080, '
                         'and never as a list of simulator UDIDs or names, or VM names or kinds.')
    return values


def settings(directory=None):
    from .scheduler import machine_settings
    return machine_settings(directory)['reaper']


def _directory(directory=None):
    from .resources import HostResourceSlots
    return HostResourceSlots(directory).directory


def booted(run=subprocess.run):
    """The booted simulators: [{udid, name, runtime}]; [] where simctl is missing."""
    try:
        found = run(['xcrun', 'simctl', 'list', 'devices', 'booted', '-j'], capture_output=True, text=True,
                    timeout=60)
        devices = json.loads(found.stdout or '{}').get('devices', {})
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return [dict(udid=row['udid'].upper(), name=row.get('name', ''), runtime=runtime.rsplit('.', 1)[-1])
            for runtime, rows in devices.items() for row in rows if row.get('state') == 'Booted']


def processes(run=subprocess.run):
    """[(seconds running, argv0 name, command line)] for every process on the host."""
    try:
        found = run(['ps', '-axww', '-o', 'etime=', '-o', 'command='], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in found.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            rows.append((_seconds(parts[0]), program(parts[1]), parts[1]))
    return rows


def program(command, exists=os.path.isfile):
    """The name of the program a ps command line runs, even from a folder with spaces in its name.

    ps prints the path and arguments joined by spaces, so for a path such as
    ``/Applications/Some App.app/Contents/MacOS/tool exec ...`` the program is the shortest
    prefix that names a file; a command that is not such a path falls back to its first word.
    """
    words = command.split(' ')
    if command.startswith('/') and not exists(words[0]):
        for end in range(2, min(len(words), 16) + 1):
            if exists(' '.join(words[:end])):
                return Path(' '.join(words[:end])).name
    return Path(command.split()[0]).name if command.split() else ''


def _seconds(etime):
    """ps's [[dd-]hh:]mm:ss as seconds."""
    days, _, clock = etime.rpartition('-')
    total = 0
    for part in clock.split(':'):
        total = total * 60 + int(part or 0)
    return total + int(days or 0) * 86400


def holders(udid, rows, spawn_limit):
    """Why something holds ``udid``: the first client naming it, or ''."""
    for seconds, name, command in rows:
        if udid not in command.upper() or '/CoreSimulator/Devices/' + udid in command.upper():
            continue  # The simulator's own processes live under its device folder.
        if name not in CLIENTS:
            continue
        if ' spawn ' in command and seconds > spawn_limit:
            continue  # A forgotten simctl spawn, such as notifyutil -w.
        return f'{name} is using it: {command[:160]}'
    return ''


def simulator_app_open(rows):
    return any(name == 'Simulator' and 'Simulator.app' in command for _, name, command in rows)


def _owners():
    """{udid: (kind, record)}: kind is shared (a pool slot), recorded, xcode-default or unowned."""
    from .simulator_ledger import SimulatorLedger, inventory
    found = {}
    for row in inventory(SimulatorLedger().records()):
        record = row.get('record') or {}
        kind = 'shared' if record.get('pool') else row['owner']
        found[row['udid'].upper()] = (kind, record)
    return found


def _pool_lock(record):
    """The lease lock of a shared-pool record, or None."""
    from .simulator_pool import pool_directory
    import hashlib
    key, _, slot = record.get('pool', '').rpartition('#')
    if not key or not slot.isdigit():
        return None
    return pool_directory() / (hashlib.sha256(key.encode()).hexdigest()[:24] + f'.{slot}.lock')


def reap(directory=None, *, dry_run=None, now=None, run=subprocess.run, owners=None, lock=None, event=None,
         look_only=False):
    """One pass: shut down simulators idle past their timeout; return what it did and kept.

    ``look_only`` shuts nothing down and leaves every idle clock as it was.
    """
    from contextlib import ExitStack
    from .locking import workspace_lock
    rules = settings(directory)
    dry = (rules['dry_run'] if dry_run is None else dry_run) or look_only
    now = time.time() if now is None else now
    folder = _directory(directory)
    state_path = folder / STATE
    state = load_profile(state_path) or {}
    idle_since = dict(state.get('idle_since', {}))
    rows = processes(run)
    app_open = simulator_app_open(rows)
    owners = _owners() if owners is None else owners
    lock = lock or workspace_lock
    result = dict(dry_run=dry, shutdown=[], kept=[])
    seen = set()
    for device in booted(run):
        udid, name = device['udid'], device['name']
        seen.add(udid)
        kind, record = owners.get(udid, ('unowned', {}))
        timeout = rules['shared_minutes' if kind == 'shared' else 'recorded_minutes' if kind == 'recorded'
                        else 'unowned_minutes'] * 60
        row = dict(udid=udid, name=name, owner=kind)
        reason = ''
        if udid in rules['never'] or name in rules['never']:
            reason = 'on the never-reap list'
        elif kind in ('unowned', 'xcode-default') and app_open:
            reason = 'Simulator.app is open'
        else:
            reason = holders(udid, rows, timeout)
        guard = ExitStack()
        if not reason and kind == 'shared' and (path := _pool_lock(record)) is not None:
            try:
                # Held through the shutdown, so no lease starts on a device going down.
                guard.enter_context(lock(path))
            except RuntimeError:
                reason = 'leased'
        with guard:
            if reason:
                idle_since.pop(udid, None)
                result['kept'].append(dict(row, reason=reason))
                continue
            since = idle_since.setdefault(udid, now)
            if now - since < timeout:
                result['kept'].append(dict(row, reason=f'idle {int((now - since) // 60)} of {timeout // 60:g} min'))
                continue
            entry = dict(row, reason=f'nothing used it for {int((now - since) // 60)} min '
                                     f'(the {kind} limit is {timeout // 60:g} min)', at=round(now))
            if not dry:
                folder.mkdir(parents=True, exist_ok=True)
                # Logged first, so a pass cut short by its process exiting still says what it did.
                with (folder / LOG).open('a', encoding='utf-8') as log:
                    log.write(json.dumps(entry) + '\n')
                try:
                    run(['xcrun', 'simctl', 'shutdown', udid], capture_output=True, text=True, timeout=120, check=True)
                except (OSError, subprocess.SubprocessError) as error:
                    entry['error'] = str(error)[:300]
                    with (folder / LOG).open('a', encoding='utf-8') as log:
                        log.write(json.dumps(dict(udid=udid, at=round(now), error=entry['error'])) + '\n')
                idle_since.pop(udid, None)
            result['shutdown'].append(entry)
            if event:
                event(('Would shut down ' if dry else 'Shut down ') + f'{name} ({udid}): {entry["reason"]}.')
    try:  # The Manager's own VMs: never let them stop the simulator pass.
        from . import vm_reaper
        def write(entry):
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / LOG).open('a', encoding='utf-8') as log:
                log.write(json.dumps(entry) + '\n')
        result['vms'] = vm_reaper.reap(rules, dry=dry, now=now, rows=rows, directory=directory, event=event,
                                       log=write, save=not look_only)
    except Exception as error:
        result['vms'] = dict(shutdown=[], kept=[], error=f'{type(error).__name__}: {error}'[:300])
    if look_only:
        return result
    folder.mkdir(parents=True, exist_ok=True)
    save_profile(state_path, dict(last_pass=now, idle_since={key: value for key, value in idle_since.items()
                                                             if key in seen}),
                 allowed={'last_pass', 'idle_since'})
    return result


def disabled():
    return os.environ.get(ENVIRONMENT, '').lower() in ('0', 'off', 'false', 'no')


def maybe_reap(directory=None, event=None):
    """A pass when one is due, for runs and slot jobs; never raises, and is off in tests."""
    if disabled() or sys.platform != 'darwin':
        return None
    from .locking import workspace_lock
    try:
        if not settings(directory)['enabled']:
            return None
        folder = _directory(directory)
        if time.time() - (load_profile(folder / STATE) or {}).get('last_pass', 0) < PASS_SECONDS:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        with workspace_lock(folder / '.reaper.lock'):  # Another process's pass: skip this one.
            if time.time() - (load_profile(folder / STATE) or {}).get('last_pass', 0) < PASS_SECONDS:
                return None
            return reap(directory, event=event)
    except Exception:  # Reaping is housekeeping: it must never stop the work that triggered it.
        return None


def in_background(directory=None):
    """Start maybe_reap on a thread, so the work that triggered it does not wait; return the thread."""
    import threading
    thread = threading.Thread(target=maybe_reap, args=(directory,), name='idle-reaper', daemon=True)
    thread.start()
    return thread


def run(directory=None, *, dry_run=None):
    """``build-manager reap``: one pass now, whatever the last pass's time, under the pass lock."""
    from .locking import workspace_lock
    folder = _directory(directory)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        guard = workspace_lock(folder / '.reaper.lock')
        guard.__enter__()
    except RuntimeError:
        return dict(status='busy', message='Another reaper pass is running.')
    try:
        notes = []
        result = reap(directory, dry_run=dry_run, event=notes.append)
    finally:
        guard.__exit__(None, None, None)
    count = len(result['shutdown'])
    vms = len(result.get('vms', {}).get('shutdown', ()))
    verb = 'Would shut down' if result['dry_run'] else 'Shut down'
    return dict(result, status='passed', message=f'{verb} {count} idle simulator{"s" * (count != 1)}'
                + (f' and {vms} idle VM{"s" * (vms != 1)}' if vms else '') + f'; kept {len(result["kept"])}.', notes=notes)
