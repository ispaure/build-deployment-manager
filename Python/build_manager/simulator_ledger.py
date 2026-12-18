# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Which iOS simulators on this Mac a project created through the Manager.

``AppleSimulators`` reserves a record before ``simctl create`` and removes it
after ``simctl delete``, so a simulator that is neither recorded here nor one
of Xcode's defaults was made some other way and can be reported as unowned.
The ledger only records: it never creates, boots, erases or deletes devices.

Simulators are host-wide, so the ledger lives under the host's default
application data folder even when the Manager uses another ``--registry``.
"""
from datetime import datetime, timezone
import os
from pathlib import Path
import plistlib
from uuid import UUID, uuid4

from .locking import workspace_lock
from .profiles import load_profile, save_json

PROJECT_ID_ENVIRONMENT = 'BUILD_MANAGER_PROJECT_ID'
PROJECT_ENVIRONMENT = 'BUILD_MANAGER_PROJECT'
FIELDS = ('project_id', 'project', 'udid', 'name', 'purpose', 'created', 'device_type', 'runtime', 'pool')
_LOCK_WAIT = 30


def ledger_directory():
    from .registry import config_directory
    return config_directory() / 'simulators'


def devices_directory(home=None):
    """CoreSimulator's default device set for this user."""
    return Path(home or Path.home()) / 'Library/Developer/CoreSimulator/Devices'


def device_name(udid, home=None):
    """The device's name from its own device.plist, or '' when unreadable."""
    try:
        with open(devices_directory(home) / str(UUID(udid)).upper() / 'device.plist', 'rb') as file:
            name = plistlib.load(file).get('name')
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ''
    return name if isinstance(name, str) else ''


def _plist(path):
    try:
        with open(path, 'rb') as file:
            value = plistlib.load(file)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}
    return value if isinstance(value, dict) else {}


def xcode_default_udids(devices_root):
    """UDIDs CoreSimulator created as defaults, plus watches paired with them."""
    device_set = _plist(Path(devices_root) / 'device_set.plist')
    defaults = {str(udid).upper() for runtime in (device_set.get('DefaultDevices') or {}).values()
                if isinstance(runtime, dict) for udid in runtime.values() if isinstance(udid, str)}
    for pair in (device_set.get('DevicePairs') or {}).values():
        if isinstance(pair, dict):
            members = {str(pair.get(side, '')).upper() for side in ('companion', 'gizmo')}
            if members & defaults:
                defaults |= members - {''}
    return defaults


def simulator_devices(devices_root):
    """(udid, device.plist values) for each device folder in a CoreSimulator device set."""
    try:
        entries = sorted(os.scandir(devices_root), key=lambda entry: entry.name)
    except OSError:
        return []
    devices = []
    for entry in entries:
        if entry.is_dir(follow_symlinks=False):
            info = _plist(Path(entry.path) / 'device.plist')
            if info.get('UDID'):
                devices.append((entry.name.upper(), info))
    return devices


def inventory(records, devices_root=None):
    """Every device in the default device set with its ``owner``: 'recorded', 'xcode-default' or 'unowned'.

    Reads CoreSimulator's plists only; recorded rows carry their ledger record.
    """
    devices_root = Path(devices_root) if devices_root else devices_directory()
    by_udid, pending = owner_index(records)
    defaults = xcode_default_udids(devices_root)
    rows = []
    for udid, info in simulator_devices(devices_root):
        name = str(info.get('name') or udid)
        record = by_udid.get(udid) or pending.get(name)
        owner = 'recorded' if record else 'xcode-default' if udid in defaults else 'unowned'
        rows.append(dict(udid=udid, name=name, owner=owner, runtime=str(info.get('runtime', '')),
                         device_type=str(info.get('deviceType', '')), record=record))
    return rows


def _text(value, limit=200):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError('Simulator ledger values must be short single-line text.')
    return value


def _udid(value):
    return None if value is None else str(UUID(value)).upper()


class SimulatorLedger:
    """Manager-owned records of project-created simulators, keyed by record ID."""

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else ledger_directory()
        self.path = self.directory / 'ledger.json'
        self.lock = self.directory / 'ledger.lock'

    def records(self):
        """Every record as a dict with an ``id``; pending ones have ``udid`` None."""
        values = load_profile(self.path)
        rows = values.get('records', {})
        if not isinstance(rows, dict):
            raise ValueError(f'Invalid simulator ledger: {self.path}')
        return [dict(row, id=key) for key, row in rows.items() if isinstance(row, dict)]

    def _mutate(self, action):
        with workspace_lock(self.lock, timeout=_LOCK_WAIT):
            values = load_profile(self.path)
            rows = dict(values.get('records', {}))
            result = action(rows)
            save_json(self.path, dict(schema=1, values=dict(records=rows)))
            return result

    def reserve(self, name, *, project_id=None, project=None, purpose=None, device_type=None, runtime=None,
                pool=None):
        """Record an intended create before simctl runs; return the record ID.

        A pending record (no UDID yet) still marks its name as owned, so a
        create that timed out after allocating the device is not called unowned.
        ``pool`` names a shared-pool slot (see ``simulator_pool``).
        """
        row = dict(project_id=_text(project_id), project=_text(project), udid=None, name=_text(name),
                   purpose=_text(purpose or 'disposable'), device_type=_text(device_type),
                   runtime=_text(runtime),
                   created=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        if pool is not None:
            row['pool'] = _text(pool, limit=400)
        if not row['name']:
            raise ValueError('A simulator record needs the device name.')
        key = uuid4().hex

        def add(rows):
            rows[key] = row
        self._mutate(add)
        return key

    def bind(self, key, udid):
        """Attach the UDID simctl returned to a reserved record."""
        udid = _udid(udid)

        def update(rows):
            if key not in rows:
                raise ValueError('Simulator record is missing; it was released or never reserved.')
            rows[key] = dict(rows[key], udid=udid)
        self._mutate(update)

    def adopt(self, udid, *, project_id=None, project=None, purpose='adopted', name=None, home=None):
        """Record an existing simulator a project took ownership of; return the record ID."""
        udid = _udid(udid)
        name = name or device_name(udid, home) or udid
        key = self.reserve(name, project_id=project_id, project=project, purpose=purpose)
        self.bind(key, udid)
        return key

    def release(self, *, key=None, udid=None, name=None):
        """Forget records after a verified delete; a missing ledger or record is not an error.

        Drops the record ``key``, every record bound to ``udid``, and pending
        records (no UDID) reserved under ``name``.
        """
        if not self.path.is_file():
            return 0
        udid = _udid(udid)

        def drop(rows):
            doomed = [record for record, row in rows.items()
                      if record == key or (udid is not None and row.get('udid') == udid)
                      or (name is not None and row.get('udid') is None and row.get('name') == name)]
            for record in doomed:
                del rows[record]
            return len(doomed)
        return self._mutate(drop)


def owner_index(records):
    """(by UDID, pending by name) lookups for deciding ownership."""
    by_udid, pending = {}, {}
    for row in records:
        if row.get('udid'):
            by_udid[str(row['udid']).upper()] = row
        elif row.get('name'):
            pending[row['name']] = row
    return by_udid, pending


def owner_label(row):
    return row.get('project') or row.get('project_id') or 'unattributed'


def environment_identity(environment=None):
    environment = os.environ if environment is None else environment
    return (environment.get(PROJECT_ID_ENVIRONMENT) or None, environment.get(PROJECT_ENVIRONMENT) or None)
