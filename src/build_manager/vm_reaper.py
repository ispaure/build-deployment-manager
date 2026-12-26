# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Shut down the Manager's own VMs once nothing has used them for a while.

The simulator reaper's passes (idle_reaper) also run this one. It looks only at
the guests this Manager checkout owns through its ``VM/`` receipts (the Linux and
Windows test machines and the macOS build machine) and never at any other guest.
A running guest is in use while:

* Manager code that drives it holds a use marker (``in_use``), such as a guest
  workload or a macOS build machine command, or
* a host process works with it: any process naming its UUID, such as ``prlctl`` or a
  project's own VM backend, or ``ssh``, ``rsync`` or ``scp`` through the build machine's
  SSH alias. The guest's own Parallels process (``prl_vm_app``, ``prl_macvm_app``) names
  its UUID for as long as it runs, so it is not a use, nor is a ``prlctl stop``; or
* its provisioning lock is held (setup, start or stop in progress).

A guest nothing uses is idle from the later of its last use (a marker ending, or
a pass seeing a host process use it) and the first pass that saw it running. Once
that passes ``vm_minutes`` it is shut down cleanly with the
guest's own ``stop``, which never forces it off and never discards saved state.
A guest a person started by hand (``build_manager.vm … start``, the macOS
machine's ``start``, or **Start** in the window) is left running until the
Manager next uses it. Each shutdown is logged with its reason in the reaper log.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import time

KINDS = ('linux', 'windows', 'macos')
MARKERS = 'in-use'  # inside VM/
STATE = 'vm-reaper-state.json'


def guests(checkout=None):
    """{kind: VM} for the guests this checkout owns, created without touching Parallels."""
    from .vm import LinuxVM, WindowsVM, vm_home
    from .mac_guest import MacOSVM
    home = checkout or vm_home()
    return dict(linux=LinuxVM(home), windows=WindowsVM(home), macos=MacOSVM(home))


def _markers(root):
    return Path(root) / MARKERS


def _state_path(directory=None):
    from .idle_reaper import _directory
    return _directory(directory) / STATE


def _update_state(change, directory=None):
    from .locking import workspace_lock
    from .profiles import load_profile, save_profile
    path = _state_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    with workspace_lock(path.with_name('.vm-reaper-state.lock'), timeout=10):
        state = load_profile(path) or {}
        change(state)
        save_profile(path, state, allowed={'last_used', 'manual_start', 'running_since'})


@contextmanager
def in_use(kind, *, checkout=None, directory=None, now=time.time):
    """Mark the ``kind`` guest as used by this process until the block ends.

    Ending the block records the use, so the idle clock counts from then. Failing to
    write the marker never stops the work.
    """
    from .idle_reaper import disabled
    if disabled():  # no idle passes (the test runner): nothing to mark
        yield
        return
    marker = None
    try:
        from .vm import vm_home
        # The VM folder only: no Parallels client, so this works where prlctl is missing.
        root = Path(checkout or vm_home()).resolve() / 'VM'
        marker = _markers(root) / f'{kind}.{os.getpid()}.{id(object())}.json'
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(dict(pid=os.getpid(), kind=kind, since=now())), encoding='utf-8')
    except Exception:
        marker = None
    try:
        yield
    finally:
        if marker is not None:
            marker.unlink(missing_ok=True)
        try:
            ended = now()
            def change(state):
                used = state.setdefault('last_used', {})
                used[kind] = max(used.get(kind, 0), ended)
            _update_state(change, directory)
        except Exception:  # bookkeeping never fails the work that used the guest
            pass


def started_by_hand(kind, *, directory=None, now=time.time):
    """Record that a person started the guest, so idle passes leave it until the Manager uses it."""
    from .idle_reaper import disabled
    if disabled():
        return
    try:
        _update_state(lambda state: state.setdefault('manual_start', {}).__setitem__(kind, now()), directory)
    except Exception:
        pass


def live_markers(root, kind, alive=None):
    """Use markers of ``kind`` whose process still runs; stale ones are removed."""
    from .work_queue import alive as process_alive
    alive = alive or process_alive
    found = []
    for path in sorted(_markers(root).glob(kind + '.*.json')):
        try:
            pid = int(json.loads(path.read_text(encoding='utf-8'))['pid'])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if alive(pid):
            found.append(pid)
        else:
            path.unlink(missing_ok=True)
    return found


# Parallels runs each guest in one of these; its command line carries the guest's UUID.
GUEST_PROCESSES = ('prl_vm_app', 'prl_macvm_app')


def host_users(record, kind, rows):
    """Why a host process uses the guest: the first one working with it, or ''."""
    from .mac_guest import HOST_ALIAS
    uuid = str(record.get('uuid', '')).strip('{}').lower()
    for _, name, command in rows:
        text = command.lower()
        # Any process naming the guest's UUID works with it: prlctl, or a project's own VM backend
        # holding the guest for a whole run. Not the guest's own process, which names it for as
        # long as it runs, and not a stop request.
        if name in GUEST_PROCESSES or re.search(r'/(%s)(\s|$)' % '|'.join(GUEST_PROCESSES), text):
            continue
        if uuid and uuid in text and not (name == 'prlctl' and ' stop ' in f' {text} '):
            return f'{name} is using it: {command[:160]}'
        if kind == 'macos' and name in ('ssh', 'rsync', 'scp') and HOST_ALIAS in text:
            return f'{name} is connected to it: {command[:160]}'
    return ''


def reap(rules, *, dry=False, now=None, rows=None, vms=None, directory=None, event=None, log=None, alive=None,
         save=True):
    """One pass over the owned guests; returns {shutdown, kept} rows for the reaper's result.

    A dry pass shuts nothing down but still keeps the idle clocks, unless ``save`` is False.
    """
    from .locking import workspace_lock
    from .profiles import load_profile
    now = time.time() if now is None else now
    timeout = rules.get('vm_minutes', 30) * 60
    vms = guests() if vms is None else vms
    state = load_profile(_state_path(directory)) or {}
    last_used, manual = dict(state.get('last_used', {})), dict(state.get('manual_start', {}))
    running_since = dict(state.get('running_since', {}))
    seen_use = {}
    result = dict(shutdown=[], kept=[])
    for kind, vm in vms.items():
        try:
            record, row = vm.resolve_owned_guest()
        except (OSError, ValueError, RuntimeError):
            continue  # not created, unreadable, or not this checkout's: never touched
        if not record or not row or row.get('status') != 'running':
            running_since.pop(kind, None)
            continue
        # The clock counts from the later of its last use and when a pass first saw it
        # running, so a guest someone started outside the Manager also gets its full time.
        first_seen = running_since.setdefault(kind, now)
        entry = dict(vm=vm.name, kind=kind, uuid=record['uuid'])
        reason = ''
        if vm.name in rules.get('never', ()) or kind in rules.get('never', ()):
            reason = 'on the never-reap list'
        elif live_markers(vm.root, kind, alive):
            reason = 'the Manager is using it'
        elif manual.get(kind, 0) > last_used.get(kind, 0):
            reason = 'started by hand; it is left running until the Manager uses it'
        else:
            reason = host_users(record, kind, rows or ())
        if not reason:
            try:
                with workspace_lock(vm.root / '.provision.lock'):
                    pass
            except RuntimeError:
                reason = 'it is being set up, started or stopped'
        if reason:
            if not reason.startswith(('on the never', 'started by hand')):
                seen_use[kind] = now  # a use seen in passing counts like a recorded one
            result['kept'].append(dict(entry, reason=reason))
            continue
        since = max(first_seen, last_used.get(kind, 0))
        if now - since < timeout:
            result['kept'].append(dict(entry, reason=f'idle {int((now - since) // 60)} of {timeout // 60:g} min'))
            continue
        entry.update(reason=f'nothing used it for {int((now - since) // 60)} min (the VM limit is {timeout // 60:g} min)',
                     at=round(now))
        if not dry:
            if log:
                log(entry)
            try:
                vm.power('stop')
                running_since.pop(kind, None)
            except Exception as error:  # a guest that will not stop stays up and is reported
                entry['error'] = str(error)[:300]
                if log:
                    log(dict(vm=vm.name, at=round(now), error=entry['error']))
        result['shutdown'].append(entry)
        if event:
            event(('Would shut down ' if dry else 'Shut down ') + f'{vm.name}: {entry["reason"]}.')
    if save:
        def change(current):
            current['running_since'] = running_since
            used = current.setdefault('last_used', {})
            for kind, moment in seen_use.items():
                used[kind] = max(used.get(kind, 0), moment)
        try:
            _update_state(change, directory)
        except Exception:
            pass
    return result
