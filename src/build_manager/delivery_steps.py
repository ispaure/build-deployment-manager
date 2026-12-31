# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Which steps of a run deliver, whether its build passed, and how a run that fell short only there reads.

A delivery step is one that hands a build to someone else, or gets a device ready to take it:
- its effect is deploy, upload or publish;
- its kind is ``connection`` (a device ready or unlock check before an install);
- a journey destination lists it (``destinations.*.steps`` or ``destinations.*.recipients.*.steps``).

Everything else is part of the build: build, test, inspect and maintain steps, set-up steps such
as installing a delivery tool (whatever Review section shows them), and dispatch steps, which
launch hosted checks. A failed one of those means the build did not pass.

``build_passed`` is True when every required step that is not a delivery passed, and there is
at least one. ``display`` adds what a person sees: a run whose ``status`` is ``failed`` while its
build passed, and whose every required step short of passed is a delivery, shows as
``passed_partial`` ("Passed*") with a short note naming what was not delivered. That is display
only: the saved ``status`` stays ``failed``, so exit codes and older readers are unchanged, and
unknown, cancelled and awaiting_review runs are never shown that way.

Headless: no Qt and no project imports. ``plan`` is a Plan or its saved data (plan.json).
"""

DELIVERY_EFFECTS = frozenset({'deploy', 'upload', 'publish'})
PARTIAL = 'passed_partial'
PENDING_NOTE = 'install pending'  # ends the note's part about pending installs
# A delivery row in one of these states leaves its outcome open, so the run is not shown as passed.
UNSETTLED = frozenset({'unknown', 'running', 'queued', 'retrying', 'waiting_resource', 'awaiting_review', 'cancelled'})


def _get(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def phases(plan):
    """{step id: (effective effect, kind, required, label)} of a plan."""
    effect = _get(plan, 'effect')
    found = {}
    for phase in _get(plan, 'phases', None) or ():
        key = _get(phase, 'id')
        if not isinstance(key, str):
            continue
        own = _get(phase, 'effect', 'inherit')
        found[key] = (effect if own in (None, 'inherit') else own, _get(phase, 'kind', ''),
                      _get(phase, 'required', True) is not False, str(_get(phase, 'label', '') or ''))
    return found


def journey_steps(plan):
    """The steps a plan's journey names under its destinations and their recipients."""
    journey = _get(plan, 'journey', None)
    destinations = journey.get('destinations') if isinstance(journey, dict) else None
    found = set()
    for row in (destinations.values() if isinstance(destinations, dict) else ()):
        if not isinstance(row, dict):
            continue
        found.update(step for step in row.get('steps') or () if isinstance(step, str))
        recipients = row.get('recipients')
        for recipient in (recipients.values() if isinstance(recipients, dict) else ()):
            if isinstance(recipient, dict):
                found.update(step for step in recipient.get('steps') or () if isinstance(step, str))
    return found


def delivery_steps(plan, known=None):
    """The IDs of a plan's delivery steps (see the module notes)."""
    known = phases(plan) if known is None else known
    return {key for key, (effect, kind, _, _) in known.items()
            if effect in DELIVERY_EFFECTS or kind == 'connection'} | journey_steps(plan)


def _required(row, known):
    return row.get('required', known.get(row.get('id'), (None, None, True))[2]) is not False


def build_passed(plan, rows):
    """Whether every required step that is not a delivery passed, and at least one such step exists.

    ``rows`` are the run's step records ({id, status, required}).
    """
    known = phases(plan)
    delivering = delivery_steps(plan, known)
    built = [row for row in rows if isinstance(row, dict) and row.get('id') not in delivering and _required(row, known)]
    return bool(built) and all(row.get('status') == 'passed' for row in built)


def _words(value):
    return str(value or '').replace('_', ' ')


def display(plan, rows, status, pending=None):
    """{build_passed, display_status, display_note} for a finished run.

    ``display_status`` is ``status``, or ``passed_partial`` for a failed run that fell short only
    at its deliveries; ``display_note`` then says what was not delivered, such as
    "Not installed on YAGI-IPAD (unreachable); install pending". ``pending`` is the run's
    pending installs (pending_installs.run_pending), read from the plan when None.
    """
    rows = [row for row in rows if isinstance(row, dict)]
    passed = build_passed(plan, rows)
    facts = dict(build_passed=passed, display_status=status, display_note='')
    if status != 'failed' or not passed:
        return facts
    known = phases(plan)
    delivering = delivery_steps(plan, known)
    short = [row for row in rows if _required(row, known) and row.get('status') != 'passed']
    if not short or any(row.get('id') not in delivering for row in short):
        return facts
    if pending is None:
        from .pending_installs import run_pending
        try:
            pending = run_pending(plan, rows)
        except (TypeError, KeyError, AttributeError, ValueError):
            pending = []
    pending = [entry for entry in pending if isinstance(entry, dict)]
    named = {entry.get('step') for entry in pending} | {name for entry in pending for name in entry.get('blocked_by') or ()}
    others = [row for row in short if row.get('id') not in named]
    if any(row.get('status') in UNSETTLED for row in others):
        return facts
    parts = []
    if pending:
        parts.append('not installed on ' + ', '.join(
            f"{entry.get('label') or entry.get('device') or entry.get('step')} ({_words(entry.get('reason') or 'unreachable')})"
            for entry in pending) + '; ' + PENDING_NOTE)
    failed = [row for row in others if row.get('status') != 'skipped'] or others
    if failed:
        parts.append(', '.join(f"{known.get(row['id'], ('', '', True, ''))[3] or row['id']} {_words(row.get('status'))}"
                               for row in failed))
    note = '; '.join(parts)
    return dict(facts, display_status=PARTIAL, display_note=note[:1].upper() + note[1:])


def shown(row):
    """The state a run row (history.progress) is shown with: its display_status, else its status."""
    return (row or {}).get('display_status') or (row or {}).get('status')


def succeeded(row):
    """Whether a run row counts as a success: it passed, or passed short of its deliveries."""
    return shown(row) in ('passed', PARTIAL)
