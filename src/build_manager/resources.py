# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Host-wide bounded slots acquired in stable order across manager processes."""
from contextlib import contextmanager,ExitStack
import hashlib
import os
from pathlib import Path
import time

from .locking import workspace_lock
from .profiles import load_profile,save_profile
from .registry import config_directory


# Machine-set capacities (scheduler classes) may change between runs: a lowered capacity only
# stops new admissions to the slots above it, so no reconcile is needed.
ELASTIC='class:'
OVERRIDE = 'BUILD_MANAGER_RESOURCES'


def default_directory():
    """The host's admission folder: ``BUILD_MANAGER_RESOURCES`` when set, else the configuration's.

    The override gives a group of processes a line of their own, as the contract suite does for
    its fixtures, so they never hold this host's slots or wait in its line.
    """
    override = os.environ.get(OVERRIDE, '').strip()
    return Path(override) if override else config_directory() / 'resources'


class HostResourceSlots:
    def __init__(self,directory=None):
        self.directory=Path(directory) if directory else default_directory()

    @contextmanager
    def acquire(self,requirements,capacities,*,cancelled,timeout,event=lambda value:None,cleanup=False,
                cancel_before_admission=True, validate=lambda: None, limits=None, ticket=None):
        """Admit cleanup despite cancellation; whole-plan locks may guard that cleanup.

        ``limits(name)`` may return how many of a resource's ``capacity`` slots may be held
        right now, such as fewer while the host is busy; it runs under the configuration
        lock, and admission counts every held slot, not only the low-numbered ones.

        A timeout of None waits until cancellation: a phase queued behind slots its
        own plan or another run holds is not running, so the wait is not its budget.

        ``ticket`` (a work_queue.Ticket) puts the job in the host-wide line for the resources
        it ``applies`` to: a free slot goes to the best-ranked waiting job, not the first to probe.
        """
        try:
            yield from self._acquire(requirements, capacities, cancelled=cancelled, timeout=timeout, event=event,
                                     cleanup=cleanup, cancel_before_admission=cancel_before_admission,
                                     validate=validate, limits=limits, ticket=ticket)
        finally:
            if ticket is not None:
                ticket.close()

    def _acquire(self, requirements, capacities, *, cancelled, timeout, event, cleanup, cancel_before_admission,
                 validate, limits, ticket):
        check_admission = cancel_before_admission and not cleanup
        if not requirements:
            validate()
            if check_admission and cancelled.is_set():
                raise RuntimeError('Resource wait cancelled or timed out.')
            yield
            return
        started=time.monotonic();last_wait=None
        # Back off while a slot stays busy: each probe takes the configuration
        # lock and reads profiles. Waits can last hours; admission latency stays under 0.5 s.
        delay=.05
        while True:
            if check_admission and cancelled.is_set():
                raise RuntimeError('Resource wait cancelled or timed out.')
            held=ExitStack()
            name, amount, capacity = 'resource-configuration', 1, 1
            try:
                with workspace_lock(self.directory/'configuration.lock'):
                    validate()
                    for name,amount in sorted(requirements.items()):
                        capacity=capacities.get(name,1)
                        if type(amount) is not int or type(capacity) is not int or not 1<=amount<=capacity<=64:
                            raise ValueError('Invalid resource capacity requirement: '+name)
                        key=hashlib.sha256(name.encode()).hexdigest()
                        path=self.directory/(key+'.json');saved=load_profile(path)
                        if saved and saved.get('capacity')!=capacity and not name.startswith(ELASTIC):
                            raise ValueError('Resource capacity changed; explicitly reconcile idle host configuration: '+name)
                        if not saved or 'name' not in saved or saved.get('capacity')!=capacity:
                            save_profile(path,{'name':name,'capacity':capacity},allowed={'name','capacity'})
                        limit=limits(name) if limits else None
                        lined = ticket is not None and ticket.applies(name)
                        if limit is None and lined:
                            limit=capacity
                        if limit is None:
                            acquired=0
                            for slot in range(capacity):
                                try:held.enter_context(workspace_lock(self.directory/f'{key}.{slot}.lock'))
                                except RuntimeError:continue
                                acquired+=1
                                if acquired==amount:break
                            if acquired<amount:raise RuntimeError('Waiting for resource: '+name)
                        else:
                            free=[];busy_slots=[]
                            for slot in range(capacity):
                                probe=ExitStack()
                                try:probe.enter_context(workspace_lock(self.directory/f'{key}.{slot}.lock'))
                                except RuntimeError:
                                    busy_slots.append(slot);continue
                                free.append((slot,probe))
                            busy=len(busy_slots)
                            for _,probe in free[amount:]:probe.close()
                            capped=ticket.capped(name,key,busy_slots) if lined else ''
                            if capped:
                                for _,probe in free[:amount]:probe.close()
                                ticket.file(name,capped,held_back=True)
                                raise RuntimeError(f'Waiting for resource: {name} ({capped})')
                            room=min(len(free),limit-busy)
                            if room<amount:
                                for _,probe in free[:amount]:probe.close()
                                why=f'{busy} running, {limit} allowed now'
                                if lined:
                                    ticket.file(name,why)
                                raise RuntimeError(f'Waiting for resource: {name} ({why})')
                            ahead=ticket.ahead(name,key,room//amount,busy_slots) if lined else 0
                            if ahead:
                                for _,probe in free[:amount]:probe.close()
                                ticket.file(name,f'{ahead} ahead in line')
                                raise RuntimeError(f'Waiting for resource: {name} ({ahead} ahead in line)')
                            for _,probe in free[:amount]:held.enter_context(probe)
                            if lined:
                                ticket.admitted(name,key,[slot for slot,_ in free[:amount]])
                break
            except RuntimeError as error:
                held.close()
                reason=str(error)
                if reason != last_wait:
                    event(dict(type='waiting',reason=reason,resource=name,amount=amount,capacity=capacity))
                    last_wait=reason
                waited = time.monotonic()-started
                if (cancelled.is_set() and not cleanup) or timeout is not None and waited >= timeout:
                    raise RuntimeError('Resource wait cancelled or timed out.') from None
                time.sleep(delay if timeout is None else min(delay, max(0, timeout-waited)))
                delay=min(delay*1.5, .5)
            except BaseException:
                held.close();raise
        with held:
            if check_admission and cancelled.is_set():
                raise RuntimeError('Resource wait cancelled or timed out.')
            yield


def resource_label(name):
    """Make declared resource IDs readable without interpreting project commands."""
    kind, separator, scope = str(name).partition(':')
    label = kind.replace('.', ' ').replace('-', ' ').replace('_', ' ').capitalize()
    return label + (' · ' + scope if separator else '')


def resource_details(plan, key):
    """Declared sharing explains possible waits before a run starts."""
    from .plan_summary import phase_title
    phases = {phase.id: phase for phase in plan.phases}
    lines = []
    for name, amount in phases[key].resources.items():
        lines.append('Shared resource: ' + resource_label(name) +
                     f' ({amount} of {plan.capacities.get(name, 1)} slots)')
        peers = [phase_title(phase) for phase in plan.phases if phase.id != key and name in phase.resources]
        if peers:
            lines.append('Also requested by: ' + ', '.join(peers))
    if lines:
        lines.append('Only steps competing for these resources wait; independent platform work can overlap.')
    return lines
