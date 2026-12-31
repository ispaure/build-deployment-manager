# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""What a run is doing now, in a few words for the project list and a fuller line for its tooltip.

Headless: it reads a history row (history.progress) and a queue snapshot
(scheduler.queue_snapshot), and never touches the run or the line.
"""
from datetime import datetime, timezone

from .delivery_steps import PARTIAL


def minutes(seconds):
    """'<1 min', '6 min' or '1 h 5 min'."""
    seconds = max(0, int(seconds or 0))
    if seconds < 60:
        return '<1 min'
    hours, rest = divmod(seconds // 60, 60)
    return f'{hours} h {rest} min' if hours else f'{rest} min'


def ordinal(number):
    suffix = 'th' if 10 <= number % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')
    return f'{number}{suffix}'


def since(started, now):
    try:
        moment = datetime.fromisoformat(started)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (now - moment).total_seconds())


LIMIT = 56  # characters in the project list; the tooltip has the rest


def compact(text):
    return text if len(text) <= LIMIT else text[:LIMIT - 1].rstrip() + '…'


def waiting_only(row, queue):
    """Whether every step the run has going is waiting in the host line."""
    steps = {step['id'] for step in row.get('steps') or ()}
    lined = {ticket.get('step') for ticket in (queue or {}).get('tickets', ()) if ticket.get('project') == row.get('project')}
    return bool(steps) and steps <= lined


def describe(row, queue=None, now=None):
    """(text, detail) for a run row: what it waits for or runs now, or why it failed.

    Returns ('', '') when the row's status says enough by itself.
    """
    now = now or datetime.now(timezone.utc)
    status = row.get('status')
    if status == 'failed' and row.get('display_status') == PARTIAL:
        # The build and its checks passed; only deliveries fell short (delivery_steps.display).
        devices = row.get('pending_installs') or []
        note = str(row.get('display_note') or 'A delivery did not complete')
        return (compact('Completed* · ' + ('install pending · ' + ', '.join(devices) if devices else note)),
                'The build passed. ' + note.rstrip('.') + '.' + (
                    ' Run build-manager install-pending --confirm once it is unlocked.' if devices else ''))
    if status == 'failed' and row.get('outcome') == 'install_pending' and row.get('pending_installs'):
        # The build passed; only devices that were locked or away fell short.
        devices = row['pending_installs']
        return (compact('Install pending · ' + ', '.join(devices)),
                'The build passed. Nothing was installed on ' + ', '.join(devices) + ': it was locked, asleep or '
                'away. Run build-manager install-pending --confirm once it is unlocked.')
    if status == 'failed':
        reason = row.get('error') or ''
        step = row.get('failed_step') or ''
        short = reason if len(reason) <= 60 else reason[:57].rstrip() + '…'
        return (('Failed · ' + short) if short else 'Failed',
                ' · '.join(part for part in (step and 'Step ' + step, reason) if part))
    if status not in {'running', 'queued'}:
        return '', ''
    steps = row.get('steps') or []
    queue = queue or {}
    ids = {step['id'] for step in steps}
    tickets = [ticket for ticket in queue.get('tickets', ())
               if ticket.get('project') == row.get('project') and ticket.get('step') in ids]
    waiting = {ticket['step'] for ticket in tickets}
    active = sorted((step for step in steps if step['id'] not in waiting),
                    key=lambda step: since(step.get('started_at'), now) or 0, reverse=True)
    lines = []
    for ticket in tickets:
        lines.append(wait_line(ticket, queue))
    for step in active:
        seconds = since(step.get('started_at'), now)
        wait = device_wait(step)
        lines.append(' · '.join(part for part in (step.get('label') or step['id'], step['id'] if step.get('label') else '',
                                                   minutes(seconds) if seconds is not None else '') if part)
                     + (f" ({wait['action']} to continue the install)" if wait else ''))
    devices = [step for step in active if device_wait(step)]
    if devices:
        # Someone has to act: that leads, ahead of steps that are only busy.
        step = devices[0]
        wait = device_wait(step)
        seconds = since(wait.get('since'), now)
        text = 'Waiting for unlock · ' + str(wait.get('device') or step.get('label') or step['id'])
        text += f' · {minutes(seconds)}' if seconds is not None else ''
        text += f' +{len(active) - 1}' if len(active) > 1 else ''
    elif active:
        step = active[0]
        seconds = since(step.get('started_at'), now)
        text = (step.get('label') or step['id']) + (f' +{len(active) - 1}' if len(active) > 1 else '')
        text += f' · {minutes(seconds)}' if seconds is not None else ''
        if tickets:
            text += f' · {len(tickets)} waiting'
    elif tickets:
        ticket = min(tickets, key=lambda ticket: (ticket.get('position') or 1 << 30, -ticket['waited_seconds']))
        text = wait_text(ticket, queue)
    else:
        # Admitted but not yet in a step: the run waits for its own locks, or moves between steps.
        elapsed = since(row.get('started_at'), now)
        text = ('Starting' if status == 'queued' else 'Between steps') + (
            f' · {minutes(elapsed)} in' if elapsed is not None else '')
    return text, '\n'.join(lines)


def device_wait(step):
    """The device a running step waits for someone to unlock or wake, or None."""
    wait = step.get('device_wait')
    return wait if isinstance(wait, dict) and wait.get('action') else None


def waiting_for_device(row):
    """Whether a running run has a step waiting for someone to unlock or wake a device."""
    return row.get('status') in {'running', 'queued'} and any(device_wait(step) for step in row.get('steps') or ())


def held_back(ticket, queue):
    """Why fewer slots are allowed than the class has, or ''."""
    work_class = ticket.get('class')
    allowed, capacity = queue.get('allowed', {}).get(work_class), queue.get('capacities', {}).get(work_class)
    if queue.get('mode') == 'busy' and allowed is not None and capacity and allowed < capacity:
        return f'{allowed} of {capacity} allowed now because the Mac is busy'
    return ''


def wait_text(ticket, queue):
    # The place leads, so a narrow list still shows it when the rest is elided.
    place = ticket.get('position')
    parts = ['Next in line' if place == 1 else f'{ordinal(place)} in line' if place else 'Held by project limit',
             f"{ticket.get('class')} slot"]
    if held_back(ticket, queue):
        parts.append('Mac busy')
    parts.append(minutes(ticket.get('waited_seconds')))
    return ' · '.join(parts)


def wait_line(ticket, queue):
    """The tooltip line: the step, its place and every reason it waits."""
    extra = [reason for reason in (ticket.get('reason'), held_back(ticket, queue)) if reason]
    return f"{ticket.get('step')}: {wait_text(ticket, queue)}" + (' (' + '; '.join(extra) + ')' if extra else '')
