# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Bounded, machine-readable notices from a device install: which device to unlock or wake.

A device install step prints one marker line per notice; the executor turns it
into a ``waiting_for_device`` event (once per device per run) and keeps the
latest notice on the step's record, so the CLI result can say what to do next.
Uses only the standard library.
"""
import json

PREFIX = '@@BUILD_MANAGER_DEVICE@@'
# waiting_for_device: someone must unlock or wake it; device_ready: it is being tried again;
# device_not_ready: the wait ended with nothing installed.
KINDS = ('waiting_for_device', 'device_ready', 'device_not_ready')
REASONS = ('not_unlocked_recently', 'not_unlocked_since_boot', 'unreachable')
# Seconds an install step may wait for someone to unlock or wake a device. The
# CLI sets it (default 0: return at once with a resumable step); unset, the
# step waits the full UNLOCK_WAIT, as Manager window runs do.
WAIT_ENVIRONMENT = 'BUILD_MANAGER_DEVICE_WAIT'
MAX_WAIT = 3600


def notice_line(kind, *, device, udid, reason, action, wait_seconds=0):
    """The marker line for one notice; raises ValueError for fields parse_device_notice would refuse."""
    line = PREFIX + json.dumps(dict(schema=1, kind=kind, device=device, udid=udid, reason=reason,
                                    action=action, wait_seconds=wait_seconds), ensure_ascii=True)
    if parse_device_notice(line) is None:
        raise ValueError('Invalid device notice.')
    return line


def parse_device_notice(line):
    """The notice in a marker line, or None for any other or malformed line."""
    line = line.rstrip('\r\n')
    if not line.startswith(PREFIX) or len(line) > 4096:
        return None
    try:
        event = json.loads(line[len(PREFIX):])
    except ValueError:
        return None
    if not isinstance(event, dict) or event.get('schema') != 1 or event.get('kind') not in KINDS:
        return None
    result = dict(kind=event['kind'])
    for key, limit in (('device', 200), ('udid', 200), ('reason', 64), ('action', 500)):
        value = event.get(key, '')
        if not isinstance(value, str) or len(value) > limit:
            return None
        result[key] = value
    if not result['device'] or not result['udid']:
        return None
    if result['reason'] not in REASONS or not result['action']:
        return None
    wait = event.get('wait_seconds', 0)
    if type(wait) is not int or not 0 <= wait <= MAX_WAIT:
        return None
    result['wait_seconds'] = wait
    return result


def device_wait(environment, default):
    """The wait the environment allows, within 0..MAX_WAIT; the default when unset or unreadable."""
    value = (environment.get(WAIT_ENVIRONMENT) or '').strip()
    if not value.isdecimal():
        return default
    return min(int(value), MAX_WAIT)
