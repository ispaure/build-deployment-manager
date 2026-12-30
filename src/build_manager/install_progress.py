# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Whether an install is still moving, so a long copy runs on and only a stuck one is stopped.

devicectl reports no progress, but each device it talks to has its own tunnel interface on the
Mac, over Wi-Fi or USB, and the system counts the bytes sent through it. A copy counts as moving
while at least STEP bytes a minute leave for the device; the Manager's own small queries to it
stay far below that. After STALL_SECONDS without that much, the copy is stuck. The device may
also need that long, silent, to unpack a large app once it has it all. Where the counter can't be
read, the copy gets a limit that grows with the app's size instead.
"""
import os
from pathlib import Path
import re
import subprocess
import time

STALL_SECONDS = 600
STEP = 1_000_000
WINDOW_SECONDS = 60.0
SAMPLE_SECONDS = 5.0
RESOLVE_SECONDS = 30.0  # at most this often, look up which interface leads to the device
SLOWEST = 1_000_000  # bytes per second allowed for when nothing can be measured


class Stalled(RuntimeError):
    """Nothing more reached the device for a long time; the copy was stopped."""


def size_limit(size):
    """Seconds an install of ``size`` bytes may take when its progress can't be read."""
    return max(STALL_SECONDS, int(size / SLOWEST))


def tree_size(path):
    path = Path(path)
    try:
        if path.is_file():
            return path.stat().st_size
        return sum(os.lstat(os.path.join(folder, name)).st_size
                   for folder, _, names in os.walk(path) for name in names)
    except OSError:
        return 0


def _output(*command):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def tunnel_interface(device):
    """The Mac's interface to ``device``'s CoreDevice tunnel, such as utun12, or ''."""
    from .apple_devices import device_json
    from .device_install import ios_match
    try:
        row = ios_match(device_json(['list', 'devices'], timeout=20)['devices'], device)
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return ''
    address = ((row or {}).get('connectionProperties') or {}).get('tunnelIPAddress')
    if not isinstance(address, str) or not re.fullmatch(r'[0-9A-Fa-f:]+', address):
        return ''
    found = re.search(r'interface: (utun\d+)\s', _output('/sbin/route', '-n', 'get', '-inet6', address))
    return found[1] if found else ''


def sent_through(interface):
    """Bytes sent through ``interface`` since it came up, or None when it is gone."""
    for line in _output('/usr/sbin/netstat', '-ibn', '-I', interface).splitlines():
        fields = line.split()
        if len(fields) > 5 and fields[2].startswith('<Link#') and fields[-2].isdigit():
            return int(fields[-2])
    return None


class CopyWatch:
    """Call it often while one copy runs: it raises Stalled once the copy stopped moving.

    ``report(bytes)`` is told, now and then, how much was sent in this copy.
    """

    def __init__(self, device, app, *, report=lambda sent: None, clock=time.monotonic,
                 interface=tunnel_interface, sent=sent_through):
        self.device, self.app, self.report, self.clock = device, app, report, clock
        self.find, self.read = interface, sent
        self.started = self.moved = self.window = clock()
        self.interface, self.last, self.total, self.base = '', None, 0, 0
        self.sampled = self.resolved = None
        self.limit = None

    def __call__(self):
        now = self.clock()
        if self.sampled is not None and now - self.sampled < SAMPLE_SECONDS:
            return
        self.sampled = now
        value = self.read(self.interface) if self.interface else None
        quiet = now - self.moved >= WINDOW_SECONDS
        if (value is None or quiet) and (self.resolved is None or now - self.resolved >= RESOLVE_SECONDS):
            # Not found yet, gone, or silent: the device may have come back on another interface.
            self.resolved = now
            found = self.find(self.device)
            if found and found != self.interface:
                if not self.interface:
                    self.moved = self.window = now  # nothing could be measured until now
                self.interface, self.last = found, None
                value = self.read(found)
        if value is not None:
            if self.last is not None and value > self.last:
                self.total += value - self.last
            self.last = value
        if self.total - self.base >= STEP:
            self.base, self.moved, self.window = self.total, now, now
            self.report(self.total)
        elif now - self.window >= WINDOW_SECONDS:
            self.base, self.window = self.total, now  # too little in a minute to count
        if self.interface:
            if now - self.moved >= STALL_SECONDS:
                raise Stalled(f'The copy stalled: almost nothing was sent to {self.device} for '
                              f'{STALL_SECONDS // 60} minutes, after {self.total / 1e9:.1f} GB.')
            return
        if self.limit is None:
            self.limit = size_limit(tree_size(self.app))
        if now - self.started >= self.limit:
            raise Stalled(f'The copy did not finish in {self.limit // 60} minutes, and its progress '
                          f'could not be read.')
