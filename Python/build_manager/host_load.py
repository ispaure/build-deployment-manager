# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""How busy the host was while a step ran, and whether a timeout was starvation rather than a hang.

A step that times out while the host is far past its core count was most likely starved of CPU
by other work, not stuck. The executor samples the one-minute load average while each step runs,
records it in the step's result as ``host_load``, and marks a timeout under sustained overload as
``starved``. A starved step that is safe to repeat is retried once, after the load falls.
"""
import os
import time

SAMPLE_SECONDS = 5.0
# A timeout is starved when the mean one-minute load per core over the step reached this.
STARVED_LOAD_PER_CORE = 1.5
# Before the one retry, wait for the load per core to fall to this, for up to RETRY_WAIT_SECONDS.
RETRY_LOAD_PER_CORE = 1.0
RETRY_WAIT_SECONDS = 1800
RETRY_POLL_SECONDS = 15.0
# Only steps safe to repeat: never a deploy, upload or maintenance step.
RETRY_EFFECTS = frozenset({'test', 'build', 'inspect'})


def cores():
    return os.cpu_count() or 1


def load():
    """The one-minute load average, or None where the platform has none (Windows)."""
    try:
        return os.getloadavg()[0]
    except (AttributeError, OSError):
        return None


class LoadTracker:
    """Samples the load at most every SAMPLE_SECONDS while a step runs."""

    def __init__(self, sample=None, clock=time.monotonic):
        self.sample, self.clock = sample or (lambda: load()), clock
        self.values, self.next = [], 0.0
        self.poll(force=True)

    def poll(self, force=False):
        now = self.clock()
        if not force and now < self.next:
            return
        self.next = now + SAMPLE_SECONDS
        value = self.sample()
        if value is not None:
            self.values.append(value)

    def record(self):
        """``{cores, start, peak, mean, samples}`` with loads per host; {} without a load average."""
        self.poll(force=True)
        if not self.values:
            return {}
        return dict(cores=cores(), start=round(self.values[0], 2), peak=round(max(self.values), 2),
                    mean=round(sum(self.values) / len(self.values), 2), samples=len(self.values))


def starved(record, threshold=STARVED_LOAD_PER_CORE):
    """Whether a step's ``host_load`` shows sustained overload."""
    return bool(record) and record['mean'] / record['cores'] >= threshold


def describe(record):
    per_core = record['mean'] / record['cores']
    return (f"mean load {record['mean']:g} on {record['cores']} cores ({per_core:.1f} per core), "
            f"peak {record['peak']:g}")


def wait_for_calm(cancelled, event=lambda message: None, *, sample=None, sleep=time.sleep, clock=time.monotonic,
                  threshold=RETRY_LOAD_PER_CORE, limit=RETRY_WAIT_SECONDS):
    """Wait until the load per core falls to ``threshold``, for at most ``limit`` seconds.

    Return True when it fell, False when the wait ran out; a cancelled wait returns False at once.
    """
    sample = sample or load
    deadline, said = clock() + limit, False
    while True:
        value = sample()
        if value is None or value / cores() <= threshold:
            return True
        if cancelled() or clock() >= deadline:
            return False
        if not said:
            event(f'Waiting for the load to fall below {threshold:g} per core before retrying '
                  f'(now {value:.0f} on {cores()} cores).')
            said = True
        sleep(RETRY_POLL_SECONDS)
