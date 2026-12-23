# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The host-wide waiting line for work-class slots: priority, aging and a fair share per project.

Without a line, whichever waiting job probes first takes a freed slot. Each job waiting for a
work class instead files a ticket in ``resources/queue/<class>/``, and only the best-ranked
tickets may take the slots free now. A ticket's rank is its priority (low -1, normal 0,
high 1), plus one for every ``aging_minutes`` it has waited, so a low-priority job is never
starved, minus one for every slot of that class its project already holds, so one project
cannot fill every slot while another waits. Ties go to the ticket filed first.

Tickets and holder records name their process; a record whose process is gone, or whose slot
lock is free, is ignored and swept. Every read and write happens under the slots'
configuration lock, inside HostResourceSlots.acquire.
"""
import hashlib
import os
from pathlib import Path
import time
from uuid import uuid4

from .profiles import load_profile, save_profile

PRIORITIES = {'low': -1, 'normal': 0, 'high': 1}
PRIORITY_ENVIRONMENT = 'BUILD_MANAGER_PRIORITY'
LIMITS_ENVIRONMENT = 'BUILD_MANAGER_WORK_LIMITS'
DEFAULTS = dict(aging_minutes=10, fair_share=True)
TICKET_FIELDS = {'project', 'priority', 'filed', 'pid'}
HOLDER_FIELDS = {'project', 'pid'}


def validate(values):
    if not isinstance(values, dict) or set(values) - set(DEFAULTS):
        raise ValueError('Queue settings are ' + ', '.join(DEFAULTS) + '.')
    merged = {**DEFAULTS, **values}
    if (type(merged['aging_minutes']) not in (int, float) or not 1 <= merged['aging_minutes'] <= 1440
            or type(merged['fair_share']) is not bool):
        raise ValueError('Queue settings need aging_minutes 1–1440 and fair_share true or false.')
    return values


def priority_name(value):
    value = (value or 'normal').strip().lower()
    if value not in PRIORITIES:
        raise ValueError('A priority is low, normal or high.')
    return value


def validate_limits(values):
    """A project's ``work_limits``: the most slots of each class its jobs hold at once."""
    from .scheduler import CLASSES
    if (not isinstance(values, dict) or set(values) - set(CLASSES)
            or any(type(value) is not int or not 1 <= value <= 64 for value in values.values())):
        raise ValueError('work_limits maps work classes (' + ', '.join(CLASSES) + ') to whole numbers 1–64.')
    return values


def alive(pid):
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Ticket:
    """One job's place in line for the work classes it waits on."""

    def __init__(self, directory, *, project='', priority='normal', rules=None, clock=time.time,
                 applies=lambda name: True, limits=None):
        self.directory = Path(directory)
        self.project = project or 'ad-hoc'
        self.priority = priority_name(priority)
        self.rules = {**DEFAULTS, **(rules or {})}
        self.clock = clock
        self.applies = applies
        # The project's own lower limits, by resource name: {'class:compile': 1}.
        self.limits = dict(limits or {})
        self.id = uuid4().hex
        self.filed = {}       # name -> ticket path
        self.holding = []     # holder record paths

    def _line(self, name):
        return self.directory / 'queue' / hashlib.sha256(name.encode()).hexdigest()[:24]

    def _holder(self, key, slot):
        return self.directory / f'{key}.{slot}.holder.json'

    def rank(self, ticket, held):
        waited = max(0.0, self.clock() - ticket['filed']) / 60
        score = PRIORITIES.get(ticket.get('priority'), 0) + int(waited // self.rules['aging_minutes'])
        if self.rules['fair_share']:
            score -= held.get(ticket.get('project'), 0)
        return (-score, ticket['filed'], ticket['id'])

    def _held(self, key, busy):
        """{project: slots held} among the ``busy`` slots of one resource."""
        held = {}
        for slot in busy:
            record = load_profile(self._holder(key, slot)) or {}
            if record.get('pid') and alive(record['pid']):
                held[record.get('project')] = held.get(record.get('project'), 0) + 1
        return held

    def capped(self, name, key, busy):
        """Why the project's own limit keeps this job waiting, or ''."""
        limit = self.limits.get(name)
        if limit and self._held(key, busy).get(self.project, 0) >= limit:
            return f'{self.project} allows {limit} at once'
        return ''

    def ahead(self, name, key, room, busy):
        """How many live tickets rank before this one beyond the ``room`` slots free now; 0 admits."""
        line = self._line(name)
        if name not in self.filed:
            line.mkdir(parents=True, exist_ok=True)
            path = line / (self.id + '.json')
            save_profile(path, dict(project=self.project, priority=self.priority, filed=self.clock(),
                                    pid=os.getpid()), allowed=TICKET_FIELDS)
            self.filed[name] = path
        held = self._held(key, busy)
        tickets = []
        for path in line.glob('*.json'):
            ticket = load_profile(path) or {}
            if not ticket.get('pid') or not alive(ticket['pid']):
                path.unlink(missing_ok=True)  # Its job is gone.
                continue
            tickets.append(dict(ticket, id=path.stem))
        tickets.sort(key=lambda ticket: self.rank(ticket, held))
        place = next(index for index, ticket in enumerate(tickets) if ticket['id'] == self.id)
        return max(0, place + 1 - room)

    def admitted(self, name, key, slots):
        """Leave the line for ``name`` and record this job as the holder of ``slots``."""
        path = self.filed.pop(name, None)
        if path:
            path.unlink(missing_ok=True)
        for slot in slots:
            holder = self._holder(key, slot)
            save_profile(holder, dict(project=self.project, pid=os.getpid()), allowed=HOLDER_FIELDS)
            self.holding.append(holder)

    def close(self):
        """Leave every line and drop the holder records: on admission failure or release."""
        for path in self.filed.values():
            path.unlink(missing_ok=True)
        self.filed.clear()
        for holder in self.holding:
            holder.unlink(missing_ok=True)
        self.holding.clear()


def waiting(directory=None):
    """Every live ticket, best-ranked first per class: [{class, project, priority, waited_seconds}]."""
    from .resources import HostResourceSlots
    from .scheduler import CLASSES, resource
    folder = HostResourceSlots(directory).directory
    rows = []
    now = time.time()
    for work_class in CLASSES:
        line = folder / 'queue' / hashlib.sha256(resource(work_class).encode()).hexdigest()[:24]
        for path in sorted(line.glob('*.json')) if line.is_dir() else ():
            ticket = load_profile(path) or {}
            if ticket.get('pid') and alive(ticket['pid']):
                rows.append({'class': work_class, 'project': ticket.get('project'),
                             'priority': ticket.get('priority'), 'pid': ticket['pid'],
                             'waited_seconds': round(now - ticket.get('filed', now))})
    return sorted(rows, key=lambda row: (row['class'], -row['waited_seconds']))
