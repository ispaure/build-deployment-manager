# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Slots a Manager tool holds only while it works, not while it waits on something outside this Mac.

A device install can wait minutes for someone to unlock or wake a phone, and a TestFlight upload
waits for App Store Connect to process the build. Neither uses this Mac meanwhile, so neither
should hold a work-class slot, a device's lock or a place among its plan's workers.

The executor admits such a step as usual (``owns``), then hands the step's slots to its tool:
``BUILD_MANAGER_STEP_SLOTS`` carries what the step was admitted with, and the tool's first marker
line (``owned``) tells the executor to let them go. From then on the tool takes them itself for
each stretch of real work (``start``, and again after each wait) and gives them back for each
wait (``waiting``). Marker lines say ``queued`` while it waits for a slot, which never counts
against the step's timeout or the tool's own budget (``clock``), ``working`` once it holds them,
and ``idle`` while it holds none. An idle step doesn't count toward its plan's ``max_workers``.

Resources named ``device:*`` are the step's device lock: one transfer per device at a time. A
wait that must keep the device to itself, such as waiting for a dropped connection to come back
mid-copy, passes ``keep_device=True`` and gives back only the rest.

A tool run outside a step, or under an executor that hands nothing over, finds no spec: every
call here does nothing and the executor holds the step's slots for the whole step, as before.
Standard library and Manager modules only.
"""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import sys
from threading import Event
import time
from uuid import uuid4

ENVIRONMENT = 'BUILD_MANAGER_STEP_SLOTS'
PREFIX = '@@BUILD_MANAGER_SLOTS@@'
# owned: the tool takes over the step's slots; queued: it waits for one; working: it holds them;
# idle: it holds none while it waits on something outside this Mac.
STATES = ('owned', 'queued', 'working', 'idle')
DEVICE = 'device:'
IDLE_FOLDER = 'idle'
# The Manager's own tools that spend long stretches waiting outside this Mac: (module, action).
OWNERS = frozenset({('build_manager.device_install', 'install'), ('build_manager.testflight', 'deliver')})


def tool(argv):
    """(module, action) of a step that runs ``python ... -m MODULE ACTION``, else ('', '')."""
    argv = [str(value) for value in argv]
    if not argv or not Path(argv[0]).name.lower().startswith('python'):
        return '', ''
    try:
        index = argv.index('-m', 1)
    except ValueError:
        return '', ''
    rest = argv[index + 1:index + 3]
    return (rest[0], rest[1]) if len(rest) == 2 else ('', '')


def owns(phase):
    """Whether ``phase`` runs a Manager tool that takes its own slots while it works (OWNERS)."""
    return not phase.always and tool(phase.argv) in OWNERS


def spec(requirements, capacities, *, directory, project='', priority=None, limits=None, label=''):
    """The environment value handing ``requirements`` to the step's tool."""
    return json.dumps(dict(schema=1, directory=str(directory), requirements=dict(requirements),
                           capacities={name: capacities.get(name, 1) for name in requirements},
                           project=project or '', priority=priority or '', limits=dict(limits or {}),
                           label=str(label)[:120]), sort_keys=True)


def marker(state, **facts):
    return PREFIX + json.dumps(dict(schema=1, state=state, **facts), ensure_ascii=True, sort_keys=True)


def parse(line):
    """The marker in one output line: {state, reason, resource}, or None for any other line."""
    line = line.rstrip('\r\n')
    if not line.startswith(PREFIX) or len(line) > 2048:
        return None
    try:
        value = json.loads(line[len(PREFIX):])
    except ValueError:
        return None
    if not isinstance(value, dict) or value.get('schema') != 1 or value.get('state') not in STATES:
        return None
    result = dict(state=value['state'])
    for key in ('reason', 'resource'):
        text = value.get(key, '')
        result[key] = text[:500] if isinstance(text, str) else ''
    return result


class Wait:
    """What a wait tells ``waiting`` when it ends: retake False when no more work follows."""

    def __init__(self):
        self.retake = True


class Session:
    """The slots one step's tool holds now, taken and given back around its waits."""

    def __init__(self, values, *, output=None, clock=time.monotonic):
        self.values = values
        self.output = output
        self.clock = clock
        self.queued_seconds = 0.0  # spent waiting for slots: not part of the tool's budget
        self.device = None  # ExitStack holding the device locks
        self.work = None  # ExitStack holding the work class and every other resource
        self.idle_record = None

    def _say(self, state, **facts):
        print(marker(state, **facts), file=self.output or sys.stdout, flush=True)

    def _parts(self, device):
        requirements = self.values['requirements']
        return {name: amount for name, amount in requirements.items() if name.startswith(DEVICE) == device}

    def _acquire(self, requirements):
        from .resources import ELASTIC, HostResourceSlots
        from .scheduler import limits, ticket
        directory = self.values['directory']
        stack = ExitStack()
        if not requirements:
            return stack
        place = None
        if any(name.startswith(ELASTIC) for name in requirements):
            place = ticket(directory, project=self.values.get('project') or '',
                           priority=self.values.get('priority') or None,
                           work_limits=self.values.get('limits') or {}, label=self.values.get('label') or '')
        started, said = self.clock(), []

        def queued(value):
            if value.get('type') == 'waiting' and not said:
                said.append(True)
                self._say('queued', reason=str(value.get('reason') or '')[:500],
                          resource=str(value.get('resource') or '')[:200])
        try:
            stack.enter_context(HostResourceSlots(directory).acquire(
                requirements, self.values['capacities'], cancelled=Event(), timeout=None, event=queued,
                limits=limits(directory), ticket=place))
        finally:
            if said:
                self.queued_seconds += self.clock() - started
        return stack

    def take(self):
        """Take whatever the step's work needs that is not held now: its device first, then the rest."""
        changed = False
        if self.device is None:
            self.device = self._acquire(self._parts(True))
            changed = True
        if self.work is None:
            self.work = self._acquire(self._parts(False))
            changed = True
        if changed:
            self._say('working')

    def give_back(self, *, keep_device=False):
        if self.work is not None:
            self.work.close()
            self.work = None
        if not keep_device and self.device is not None:
            self.device.close()
            self.device = None

    @contextmanager
    def waiting(self, reason='', *, keep_device=False):
        """Hold nothing (or only the device) for the duration of a wait, then take it all again.

        The wait may set ``retake = False`` on the yielded value when it ended by giving up, so
        the tool does not queue again for work it will not do; an exception never retakes.
        """
        self.give_back(keep_device=keep_device)
        self._say('idle', reason=str(reason)[:500])
        record = self._note_idle(reason)
        wait = Wait()
        try:
            yield wait
        finally:
            if record is not None:
                record.unlink(missing_ok=True)
        if wait.retake:
            self.take()

    def _note_idle(self, reason):
        """A record ``build-manager queue`` lists: this step waits outside the Mac and holds no slot."""
        from .profiles import save_profile
        try:
            folder = Path(self.values['directory']) / IDLE_FOLDER
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f'{os.getpid()}-{uuid4().hex[:8]}.json'
            save_profile(path, dict(project=self.values.get('project') or 'ad-hoc', step=self.values.get('label') or '',
                                    reason=str(reason)[:300], since=time.time(), pid=os.getpid()),
                         allowed={'project', 'step', 'reason', 'since', 'pid'})
            return path
        except (OSError, ValueError):
            return None  # only the queue display loses it

    def close(self):
        self.give_back()


class Tracker:
    """The executor's view of one step whose tool owns its slots: what its markers say.

    ``release`` lets the executor's own hold go once the tool says ``owned``. Time the tool spends
    queued for a slot is paused (``paused``), so it never counts against the step's timeout.
    ``idle`` is True while the tool holds no slot.
    """

    def __init__(self, release, *, clock=time.monotonic):
        self.release, self.clock = release, clock
        self.owned = self.idle = False
        self.queued_since = self.idle_since = None
        self.queued_total = self.idle_total = 0.0
        self.reason = ''

    def paused(self):
        now = self.clock()
        return self.queued_total + (now - self.queued_since if self.queued_since is not None else 0.0)

    def _settle(self, now):
        if self.queued_since is not None:
            self.queued_total += now - self.queued_since
            self.queued_since = None
        if self.idle_since is not None:
            self.idle_total += now - self.idle_since
            self.idle_since = None

    def update(self, marker):
        """Apply one parsed marker; returns the state it put the step in."""
        now, state = self.clock(), marker['state']
        if state == 'owned':
            if not self.owned:
                self.owned = True
                self.release()
        elif state == 'queued':
            if self.idle_since is not None:
                self.idle_total += now - self.idle_since
                self.idle_since = None
            if self.queued_since is None:
                self.queued_since = now
            self.idle = False
            self.reason = marker.get('reason') or ''
        elif state == 'working':
            self._settle(now)
            self.idle, self.reason = False, ''
        elif state == 'idle':
            self._settle(now)
            self.idle_since, self.idle, self.reason = now, True, marker.get('reason') or ''
        return state

    def record(self, row):
        """Add what the step spent waiting to its result: slot_wait_seconds and idle_seconds."""
        self._settle(self.clock())
        if self.owned:
            row['owns_slots'] = True
        if self.queued_total >= 0.1:
            row['slot_wait_seconds'] = round(self.queued_total, 1)
        if self.idle_total >= 0.1:
            row['idle_seconds'] = round(self.idle_total, 1)


_session = None


def current():
    return _session


def start(environment=None, *, output=None):
    """Take over the step's slots if the executor handed them over; return the session or None.

    Says ``owned`` first, so the executor lets its own hold go, then takes them for the work ahead.
    """
    global _session
    if _session is not None:
        return _session
    raw = (os.environ if environment is None else environment).get(ENVIRONMENT, '')
    try:
        values = json.loads(raw) if raw else None
    except ValueError:
        values = None
    if (not isinstance(values, dict) or values.get('schema') != 1 or not isinstance(values.get('requirements'), dict)
            or not isinstance(values.get('capacities'), dict) or not values.get('directory')):
        return None
    session = Session(values, output=output)
    session._say('owned')
    session.take()
    _session = session
    return session


def stop():
    """Give everything back (the tool is done); a later start takes over afresh."""
    global _session
    if _session is not None:
        _session.close()
    _session = None


@contextmanager
def waiting(reason='', *, keep_device=False):
    """Around a wait on something outside this Mac: hold no slot meanwhile. Does nothing outside a step."""
    if _session is None:
        yield Wait()
        return
    with _session.waiting(reason, keep_device=keep_device) as wait:
        yield wait


def active():
    """Whether this process took over its step's slots, so its waits release them."""
    return _session is not None


def clock():
    """time.monotonic without the time spent waiting for slots, for a tool's own budget."""
    return time.monotonic() - (_session.queued_seconds if _session is not None else 0.0)


def idle_steps(directory=None):
    """Steps waiting outside the Mac and holding no slot: [{project, step, reason, waited_seconds}]."""
    from .profiles import load_profile
    from .resources import HostResourceSlots
    from .work_queue import alive
    folder = HostResourceSlots(directory).directory / IDLE_FOLDER
    rows, now = [], time.time()
    for path in sorted(folder.glob('*.json')) if folder.is_dir() else ():
        try:
            record = load_profile(path) or {}
        except ValueError:
            record = {}
        pid = record.get('pid')
        if not isinstance(pid, int) or not alive(pid):
            path.unlink(missing_ok=True)
            continue
        rows.append(dict(project=record.get('project') or '', step=record.get('step') or '',
                         reason=record.get('reason') or '', waited_seconds=round(now - float(record.get('since') or now))))
    return sorted(rows, key=lambda row: -row['waited_seconds'])
