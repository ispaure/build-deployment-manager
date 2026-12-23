# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Shared iOS simulators the Manager lends to project tests, one lease at a time.

Projects ask for a device type and runtime (or a family such as ``iphone``)
instead of creating a disposable simulator per run. The Manager keeps a small
pool per profile: each slot is one simulator, recorded in the simulator ledger
as ``Shared simulators``, created on first use and reused afterwards. A slot is
held by an exclusive file lock, so a crashed run frees it at once; its lease
file stays behind, and the next lease erases the device before lending it.

A clean release uninstalls every app the lease left, resets the keychain and
shuts the device down. It erases instead when left-over app copies pass
``ERASE_AFTER_DEAD_BYTES`` or the device could not be reset. A lease asked
``fresh`` starts from an erased device. Headless: no Qt, no project imports.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import time

from .locking import workspace_lock
from .profiles import load_profile, save_json

SHARED_PROJECT_ID = 'build-deployment-manager.shared'
SHARED_PROJECT = 'Shared simulators'
POOL_PURPOSE = 'shared pool'
ERASE_AFTER_DEAD_BYTES = 1024 ** 3
DEFAULT_TIMEOUT = 30 * 60
FAMILIES = ('iphone', 'ipad', 'duo')
_PLAIN = {'iphone': re.compile(r'iPhone-\d+'), 'ipad': re.compile(r'iPad-(A\d+|\d+th-generation)'),
          'duo': re.compile(r'iPhone-Duo')}
_PRODUCT = {'iphone': 'iPhone', 'ipad': 'iPad', 'duo': 'iPhone'}
_METADATA = '.com.apple.mobile_container_manager.metadata.plist'
ENVIRONMENT = dict(udid='BUILD_MANAGER_SIMULATOR_UDID', name='BUILD_MANAGER_SIMULATOR_NAME',
                   device_type='BUILD_MANAGER_SIMULATOR_DEVICE_TYPE', runtime='BUILD_MANAGER_SIMULATOR_RUNTIME')


@dataclass(frozen=True)
class Lease:
    udid: str
    name: str
    device_type: str
    runtime: str
    slot: int
    erased: bool = False            # the device was erased before this lease

    def environment(self):
        """Variables a leased command receives."""
        return {variable: getattr(self, field) for field, variable in ENVIRONMENT.items()}


def pool_directory(directory=None):
    if directory is not None:
        return Path(directory)
    from .simulator_ledger import ledger_directory
    return ledger_directory() / 'pool'


def default_capacity():
    """Simulators per profile: the Manager's per-platform test worker limit, so reserved workers never wait."""
    from .test_workers import limits
    try:
        return limits()['per_platform']
    except (OSError, ValueError):
        return 2


def _tail(identifier):
    return str(identifier).rsplit('.', 1)[-1]


def _version(text):
    return tuple(int(part) for part in str(text).split('.') if part.isdigit())


def pool_name(device_type, runtime, slot):
    """'Shared · iPhone 17 · iOS 27.3 · 1'."""
    platform, _, version = _tail(runtime).partition('-')
    return ' · '.join(('Shared', _tail(device_type).replace('-', ' '),
                       f"{platform} {version.replace('-', '.')}".strip(), str(slot + 1)))


def pool_key(device_type, runtime):
    return f'{device_type} {runtime}'


def resolve_profile(runtimes, device_types, *, device_type=None, runtime=None, family='iphone'):
    """(device_type, runtime) from ``simctl list runtimes/devicetypes --json`` output.

    Without a runtime, the newest available iOS runtime that supports the device
    type. Without a device type, the newest plain model of the family the runtime
    supports (such as iPhone 17 rather than a Pro), so leases land on few profiles.
    """
    if family not in FAMILIES:
        raise ValueError('Choose a simulator family: ' + ', '.join(FAMILIES) + '.')
    rows = [row for row in runtimes.get('runtimes', []) if row.get('platform') == 'iOS']
    if runtime:
        rows = [row for row in rows if row.get('identifier') == runtime]
        if not rows or not rows[0].get('isAvailable'):
            raise ValueError(f'Simulator runtime {runtime} is not installed or not available.')
    rows = [row for row in rows if row.get('isAvailable')]
    if device_type:
        rows = [row for row in rows if any(item.get('identifier') == device_type
                                           for item in row.get('supportedDeviceTypes', []))]
        if not rows:
            raise ValueError(f'No available iOS runtime supports {device_type}' + (f' as {runtime}.' if runtime else '.'))
    if not rows:
        raise ValueError('No available iOS simulator runtime; install one in Xcode.')
    row = max(rows, key=lambda item: _version(item.get('version', '')))
    if device_type:
        return device_type, row['identifier']
    supported = {item.get('identifier') for item in row.get('supportedDeviceTypes', [])}
    # simctl lists device types newest first within each family.
    candidates = [item['identifier'] for item in device_types.get('devicetypes', [])
                  if item.get('identifier') in supported and item.get('productFamily') == _PRODUCT[family]]
    plain = [identifier for identifier in candidates if _PLAIN[family].fullmatch(_tail(identifier))]
    chosen = plain or ([] if family == 'duo' else candidates)
    if not chosen:
        raise ValueError(f"{row['identifier']} has no {family} simulator model; pass a device type.")
    return chosen[0], row['identifier']


def installed_apps(folder):
    """Bundle IDs installed in a simulator, read from its app containers' metadata."""
    found = set()
    try:
        containers = list((Path(folder) / 'data/Containers/Bundle/Application').iterdir())
    except OSError:
        return frozenset()
    for container in containers:
        try:
            with open(container / _METADATA, 'rb') as file:
                value = plistlib.load(file).get('MCMMetadataIdentifier')
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        if isinstance(value, str) and value:
            found.add(value)
    return frozenset(found)


def _dead_bytes(folder):
    from .project_space import DEAD_APP_COPIES, measure
    dead = Path(folder) / DEAD_APP_COPIES
    return measure(dead, depth=0).size if dead.is_dir() else 0


class SimulatorPool:
    """Lends shared simulators through an ``AppleSimulators`` client."""

    def __init__(self, client, *, directory=None, devices_root=None, capacity=None, sleep=time.sleep,
                 clock=time.monotonic):
        from .simulator_ledger import devices_directory
        self.client = client
        self.directory = pool_directory(directory)
        self.devices_root = Path(devices_root) if devices_root else devices_directory()
        self.capacity = capacity
        self.sleep, self.clock = sleep, clock

    def profile(self, device_type=None, runtime=None, family='iphone'):
        if device_type and runtime:
            return device_type, runtime
        runtimes = json.loads(self.client.invoke('list', 'runtimes', '--json'))
        device_types = json.loads(self.client.invoke('list', 'devicetypes', '--json')) if not device_type else {}
        return resolve_profile(runtimes, device_types, device_type=device_type, runtime=runtime, family=family)

    def _paths(self, key, slot):
        stem = hashlib.sha256(key.encode()).hexdigest()[:24] + f'.{slot}'
        return self.directory / (stem + '.lock'), self.directory / (stem + '.json')

    def _claim(self, key, capacity, held, *, timeout, cancelled, wait):
        deadline = self.clock() + timeout
        told = False
        while True:
            if cancelled():
                raise RuntimeError('Simulator lease cancelled.')
            for slot in range(capacity):
                lock, state = self._paths(key, slot)
                try:
                    held.enter_context(workspace_lock(lock))
                except RuntimeError:
                    continue
                return slot, state
            if self.clock() >= deadline:
                raise TimeoutError(f'All {capacity} shared simulators for this profile stayed busy.')
            if not told:
                wait(f'Waiting for one of {capacity} shared simulators…')
                told = True
            self.sleep(.5)

    def _device(self, key, slot, device_type, runtime):
        """The slot's recorded simulator, created when missing; (udid, name, state)."""
        ledger = self.client.ledger
        name = pool_name(device_type, runtime, slot)
        pool = f'{key}#{slot}'
        for record in ledger.records():
            if record.get('pool') != pool:
                continue
            if not record.get('udid'):
                # A create that timed out may still have made the named device.
                found = [row['udid'] for rows in self.client.devices()['devices'].values()
                         for row in rows if row.get('name') == record.get('name')]
                if len(found) == 1:
                    ledger.bind(record['id'], found[0])
                    record = dict(record, udid=found[0])
                else:
                    ledger.release(key=record['id'])
                    continue
            row = self.client.matching(record['udid'], record['name'])
            if row is not None:
                return record['udid'], record['name'], row['state']
            ledger.release(key=record['id'])  # deleted outside the Manager
        udid = self.client.create(name, device_type, runtime, purpose=f'{POOL_PURPOSE}: {_tail(device_type)} '
                                  f'{_tail(runtime)} slot {slot + 1}', project_id=SHARED_PROJECT_ID,
                                  project=SHARED_PROJECT, pool=pool)
        return udid, name, 'Shutdown'

    def _shutdown(self, udid, name):
        row = self.client.matching(udid, name)
        if row is not None and row['state'] != 'Shutdown':
            self.client.invoke('shutdown', udid, timeout=120)

    def _erase(self, udid, name):
        self._shutdown(udid, name)
        self.client.invoke('erase', udid, timeout=300)

    def _reset(self, udid, name, erase=False):
        """Uninstall what the lease left and reset the keychain, then shut down; erase when that is not enough."""
        folder = self.devices_root / udid
        row = self.client.matching(udid, name)
        if row is None:
            return
        if erase:
            self._erase(udid, name)
        elif row['state'] == 'Booted':
            for bundle in sorted(installed_apps(folder)):
                self.client.invoke('uninstall', udid, bundle, timeout=120)
            self.client.invoke('keychain', udid, 'reset', timeout=60)
            self._shutdown(udid, name)
            if _dead_bytes(folder) >= ERASE_AFTER_DEAD_BYTES:
                self.client.invoke('erase', udid, timeout=300)
        else:
            # Apps cannot be uninstalled from a shut-down device.
            self._erase(udid, name)

    @contextmanager
    def lease(self, device_type=None, runtime=None, *, family='iphone', fresh=False, project_id=None, project=None,
              purpose=None, timeout=DEFAULT_TIMEOUT, cancelled=lambda: False, wait=lambda message: None):
        """Lend one booted shared simulator; reset and shut it down afterwards.

        A ``fresh`` lease starts and ends erased, for tests that change device-wide
        settings (appearance, content size, a Duo pose) the next borrower must not
        inherit. Waits up to ``timeout`` seconds while every slot of the profile is leased.
        """
        device_type, runtime = self.profile(device_type, runtime, family)
        key = pool_key(device_type, runtime)
        capacity = self.capacity or default_capacity()
        self.directory.mkdir(parents=True, exist_ok=True)
        with ExitStack() as held:
            slot, state_path = self._claim(key, capacity, held, timeout=timeout, cancelled=cancelled, wait=wait)
            udid, name, state = self._device(key, slot, device_type, runtime)
            interrupted = state_path.exists()
            erase = fresh or interrupted or state != 'Shutdown'
            if erase:
                self._erase(udid, name)
            save_json(state_path, dict(schema=1, values=dict(
                udid=udid, name=name, device_type=device_type, runtime=runtime, slot=slot,
                project_id=project_id or self.client.project_id, project=project or self.client.project,
                purpose=purpose, pid=os.getpid(),
                started=datetime.now(timezone.utc).isoformat(timespec='seconds'))))
            try:
                self.client.boot(udid, name=name)
                yield Lease(udid, name, device_type, runtime, slot, erase)
            except BaseException:
                self._release_quietly(udid, name, state_path, erase=fresh)
                raise
            self._reset(udid, name, erase=fresh)
            # Only a verified reset clears the marker; otherwise the next lease erases.
            state_path.unlink()

    def _release_quietly(self, udid, name, state_path, erase=False):
        """After a failed lease: reset if possible, else at least shut down; the original error wins."""
        try:
            self._reset(udid, name, erase=erase)
            state_path.unlink()
        except Exception:  # the marker stays, so the next lease erases the device
            try:
                self._shutdown(udid, name)
            except Exception:
                pass


def pool_status(directory=None):
    """Each lease file: its record and whether a lease still holds the slot ('active') or died ('interrupted')."""
    from commonUtils.persistence.locking import file_lock
    directory = pool_directory(directory)
    rows = []
    for path in sorted(directory.glob('*.json')) if directory.is_dir() else ():
        values = load_profile(path)
        lock = path.with_suffix('.lock')
        try:
            with file_lock(lock) as free:
                active = not free
        except OSError:
            active = False
        rows.append(dict(values, state='active' if active else 'interrupted'))
    return rows
