# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Install one prepared app on one selected iOS, tvOS or Android device.

Planned device steps run this module with ``python -m build_manager.device_install``:

    ready ios --device UDID                    # exit 75 while the device is unreachable
    install ios --device UDID --package app.zip|app.ipa|App.app --receipt r.json [--bundle-id ID] [--budget S]
    ready tvos --device UDID
    install tvos --device UDID --package app.zip --receipt r.json [--bundle-id ID]
    ready android --device SERIAL
    install android --device SERIAL --package app.apk --receipt r.json [--package-name ID]

iOS 17 and later go through Xcode's CoreDevice (devicectl). Older iPhones and
iPads, which CoreDevice cannot manage, go through pymobiledevice3 over USB
(see legacy_ios); the receipt records which transport installed the app.

The project builds and signs the package; this module only checks that the
package suits the device, installs those exact bytes without uninstalling,
re-signing or downgrading, and reads the installed identity back. An attempt
record precedes every install, so an interrupted one is reconciled, not repeated.
Within one step, an install whose Wi-Fi connection drops is checked on the
device once it reconnects and copied again only if it did not arrive.

Every install is tried first, locked or not: a locked iPhone often still takes
network installs. Only when devicectl refuses one because the device has not
been unlocked recently, or the device drops off the network, does the step say
which device to unlock (one notice per device, as a marker line for the
Manager's events and CLI result) and wait, as long as BUILD_MANAGER_DEVICE_WAIT
allows (the CLI's --device-wait, 0 by default; the full 10 minutes in the
Manager window), trying again when the device looks ready. If the wait runs out
before anything was installed, the step exits NOT_INSTALLED (76) and removes its
attempt record, so the planned step ends as failed and may run again rather
than as an unknown outcome.
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import zipfile

from commonUtils.runtime.streams import file_sha256

UNAVAILABLE = 75
NOT_INSTALLED = 76  # the install step ended before anything was installed; it may run again
# devicectl's words when the Wi-Fi tunnel to a device drops mid-install.
DROPPED = ('RemotePairingError', 'Connection invalid', 'IXRemoteErrorDomain error 6',
           'NWError error 60', 'tunnel connection failed', 'tunnel handshake',
           'disconnected immediately after connecting', 'CoreDeviceError error 4000',
           'XPC connection to remoteService was unavailable')
VERIFY_ATTEMPTS = 3  # reads of the installed app after a successful install
# devicectl's words when a device refuses a network install until someone unlocks it.
# These also name RemotePairingError, so they are checked before DROPPED.
LOCKED = ('CoreDeviceError error 10003', 'RemotePairingError error 1016',
          'has not been unlocked recently', 'device was still locked')
INSTALL_ATTEMPTS = 3
INSTALL_BUDGET = 840  # seconds; plans without --budget stop the install step at 900
# What new plans allow: a copy runs on while it moves (install_progress), so this only bounds
# a step nobody watches. A step may last four hours at most.
LONG_INSTALL_BUDGET = 4 * 3600 - 60
RETRY_ROOM = 150  # at least this long left to reconnect and copy again
RECONNECT_POLL = 5
UNLOCK_WAIT = 600  # the wait for an unlock in Manager window runs; the CLI waits 0 unless asked
UNLOCK_POLL = 15
DEVICE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}')

# What a device that refused an install needs, as ios_lock_check reports it (a hint only).
READY = 'ready'
LOCKED_STATE = 'locked'  # locked long enough that it refuses network installs
NOT_UNLOCKED_SINCE_BOOT = 'not-unlocked-since-boot'
UNREACHABLE = 'unreachable'  # asleep, off Wi-Fi or turned off
RETRY = 'retry'  # reachable but still reporting locked; tried again on a timer


class DeviceUnavailable(RuntimeError):
    """The device is not reachable yet; the step may be retried."""


class NotInstalled(RuntimeError):
    """The device stayed locked or away, and nothing was installed; the step may run again."""


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.partial')
    temporary.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def checked_device(value):
    if not isinstance(value, str) or not DEVICE_ID.fullmatch(value):
        raise ValueError('Device IDs use letters, digits, dots, colons, underscores or hyphens.')
    return value


# iOS ---------------------------------------------------------------------

def ios_devices():
    from .apple_devices import device_json
    try:
        return device_json(['list', 'devices'])['devices']
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        raise DeviceUnavailable('The Xcode device service is unavailable.') from error


def ios_match(devices, device):
    """Match the catalog ID (hardware UDID or CoreDevice identifier) to one paired device."""
    matches = [row for row in devices if device in (
        row.get('identifier'), (row.get('hardwareProperties') or {}).get('udid'))]
    if len(matches) > 1:
        raise ValueError('More than one paired iOS device matches ' + device + '.')
    return matches[0] if matches else None


def legacy_ready(device):
    """The lockdown summary of a USB device on iOS 16 or older, or None when it is not connected."""
    from . import legacy_ios
    try:
        row = legacy_ios.match(legacy_ios.devices(), device)
    except legacy_ios.ToolMissing:
        return None
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise DeviceUnavailable('The USB device service is unavailable: ' + str(error)) from error
    return row if row and legacy_ios.is_legacy(row) else None


def ios_transport(device):
    """('coredevice', devicectl row) or ('legacy', lockdown summary) for a reachable device."""
    from . import legacy_ios
    try:
        row = ios_match(ios_devices(), device)
    except DeviceUnavailable:
        row = None
    connection = (row or {}).get('connectionProperties') or {}
    if row is not None and connection.get('tunnelState') != 'unavailable':
        return 'coredevice', ios_ready(device, row)
    legacy = legacy_ready(device)
    if legacy is not None:
        return 'legacy', legacy
    try:
        legacy_ios.tool()
    except legacy_ios.ToolMissing:
        raise DeviceUnavailable('Waiting for the paired iOS device ' + device + '. If it runs iOS 16 or older, '
                                'install pymobiledevice3 (uv tool install pymobiledevice3) and connect it by USB.')
    raise DeviceUnavailable('Waiting for the paired iOS device ' + device +
                            ' (iOS 16 and older: connect it by USB, unlock it and trust this Mac).')


def ios_ready(device, row=None):
    if row is None:
        transport, row = ios_transport(device)
        if transport == 'legacy':
            return row
    connection = row.get('connectionProperties') or {}
    if connection.get('tunnelState') not in (None, 'connected', 'disconnected'):
        raise DeviceUnavailable('Waiting for the iOS device connection: ' + device + '.')
    if (row.get('deviceProperties') or {}).get('bootState') not in (None, 'booted'):
        raise DeviceUnavailable('Waiting for the iOS device to finish starting: ' + device + '.')
    return row


def extract_app(package, directory):
    """Return the single .app inside a ZIP or IPA, or the .app folder itself."""
    package = Path(package)
    if package.is_dir():
        if package.suffix != '.app':
            raise ValueError('Expected an .app folder, ZIP or IPA.')
        return package
    if not zipfile.is_zipfile(package):
        raise ValueError('Expected an .app folder, ZIP or IPA.')
    subprocess.run(['/usr/bin/ditto', '-x', '-k', '--norsrc', '--noextattr', '--noqtn',
                    str(package), str(directory)], check=True)
    apps = [path for path in (*Path(directory).glob('*.app'), *Path(directory).glob('Payload/*.app'))
            if path.is_dir()]
    if len(apps) != 1:
        raise ValueError('The package must contain exactly one app.')
    return apps[0]


def provisioning(app):
    profile = app / 'embedded.mobileprovision'
    if not profile.is_file():
        raise ValueError('The app has no embedded provisioning profile; device builds must be signed.')
    data = subprocess.check_output(['/usr/bin/security', 'cms', '-D', '-i', str(profile)], stderr=subprocess.DEVNULL)
    return plistlib.loads(data)


def ios_identity(app, device, bundle_id=None, *, platform='ios'):
    info = plistlib.loads((app / 'Info.plist').read_bytes())
    identity = dict(bundleIdentifier=info.get('CFBundleIdentifier'), version=info.get('CFBundleShortVersionString'),
                    bundleVersion=info.get('CFBundleVersion'))
    if any(not isinstance(value, str) or not value for value in identity.values()):
        raise ValueError('The app is missing its bundle ID, version or build.')
    if bundle_id and identity['bundleIdentifier'] != bundle_id:
        raise ValueError('The app bundle ID is not ' + bundle_id + '.')
    sdk, label = ('appletvos', 'tvOS') if platform == 'tvos' else ('iphoneos', 'iOS')
    default_sdk = 'iphoneos' if platform == 'ios' else None
    if info.get('DTPlatformName', default_sdk) != sdk:
        raise ValueError('The app was not built for ' + label + ' devices.')
    profile = provisioning(app)
    covered = {value.casefold() for value in profile.get('ProvisionedDevices', [])}
    if not profile.get('ProvisionsAllDevices') and device.casefold() not in covered:
        raise ValueError('The app\'s provisioning profile does not include device ' + device +
                         '. Register it with the team and rebuild.')
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return identity


def ios_installed(device, bundle_id, transport='coredevice'):
    if transport == 'legacy':
        from . import legacy_ios
        return legacy_ios.installed(device, bundle_id)
    from .apple_devices import device_json
    apps = device_json(['device', 'info', 'apps', '--device', device], keep_errors=True).get('apps')
    if not isinstance(apps, list):
        raise RuntimeError('The installed app list is unreadable; installation is unverified.')
    matches = [row for row in apps if isinstance(row, dict) and row.get('bundleIdentifier') == bundle_id]
    return matches[0] if len(matches) == 1 else None


def refused(error):
    """Whether devicectl refused the install because the device must be unlocked first."""
    text = getattr(error, 'stderr', None)
    return isinstance(text, str) and any(marker in text for marker in LOCKED)


def dropped(error):
    """Whether devicectl failed because the device's connection dropped, not because of the app."""
    text = getattr(error, 'stderr', None)
    return isinstance(text, str) and not refused(error) and any(marker in text for marker in DROPPED)


def matches(installed, expected):
    return installed is not None and all(installed.get(key) == value for key, value in expected.items())


UNREAD = object()  # The installed app could not be listed before the install.


def replaced(installed, previous):
    """Whether the listed app is a new installation, not the copy that was there before.

    Builds of one app often share their version and build number, so a matching
    version proves nothing after a drop: the old app would match as well. Each
    installation gets a new bundle folder on the device, so a changed folder (or
    an app that was absent before) shows the copy arrived.
    """
    if installed is None or previous is UNREAD:
        return False
    if previous is None:
        return True
    url = installed.get('url')
    return isinstance(url, str) and bool(url) and url != previous.get('url')


def listed_before(device, bundle_id):
    """The installed app before an install, None when absent, UNREAD when the device cannot say."""
    try:
        return ios_installed(device, bundle_id)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return UNREAD


def before_record(previous):
    """How the app stood before an install, for the attempt record and a later reconciliation."""
    if previous is UNREAD:
        return dict(state='unread')
    if previous is None:
        return dict(state='absent')
    return dict(state='listed', url=previous.get('url'))


def before_listing(record):
    """The inverse of before_record; UNREAD when the attempt did not record it."""
    state = record.get('state') if isinstance(record, dict) else None
    if state == 'absent':
        return None
    if state == 'listed' and isinstance(record.get('url'), str) and record['url']:
        return dict(url=record['url'])
    return UNREAD


def verified_listing(device, bundle_id, transport, *, clock=time.monotonic, sleep=time.sleep):
    """Read the installed app back, waiting out a CoreDevice drop instead of leaving the outcome unknown.

    The install itself has already succeeded here, so a dropped tunnel or an unavailable
    XPC service (error 4000) during this read says nothing about the app: wait for the
    device and read again.
    """
    deadline = clock() + INSTALL_BUDGET / 2
    for attempt in range(1, VERIFY_ATTEMPTS + 1):
        try:
            return ios_installed(device, bundle_id, transport)
        except subprocess.CalledProcessError as error:
            if transport == 'legacy' or attempt == VERIFY_ATTEMPTS or not dropped(error):
                raise
        print('The connection to ' + device + ' dropped while reading the installed app; reading it again.',
              file=sys.stderr, flush=True)
        from . import step_slots
        with step_slots.waiting('Waiting for ' + device + ' to come back', keep_device=True) as wait:
            wait.retake = back = reconnected(device, deadline, clock, sleep)
        if not back:
            raise RuntimeError('The app was installed on ' + device + ', but the device did not come back to '
                               'confirm it; reconcile this step to check it again.')


def reconnected(device, deadline, clock, sleep, notices=None):
    """Wait, within the deadline, until the device is reachable again.

    A device that is not back at the first check is announced once (wake it).
    """
    while True:
        sleep(RECONNECT_POLL)
        try:
            ios_ready(device)
            if notices is not None:
                notices.ready(device)
            return True
        except DeviceUnavailable:
            if notices is not None:
                notices.waiting(device, UNREACHABLE, int(max(0, deadline - clock())))
            if clock() + RECONNECT_POLL > deadline:
                return False


# Locked, asleep or away ----------------------------------------------------
# Apple does not say how long "unlocked recently" lasts, and a locked iPhone
# often still takes network installs while a locked iPad refuses them with
# CoreDeviceError 10003 / RemotePairingError 1016. So every install is tried
# first; the device's lock state is read only after it refused, and only as a hint.

WHY = {
    LOCKED_STATE: 'it has been locked too long to accept installs over the network.',
    NOT_UNLOCKED_SINCE_BOOT: 'it restarted and has not been unlocked since.',
    UNREACHABLE: 'it is asleep, off Wi-Fi or turned off. Wake it on the same network as this Mac, '
                 'or connect it by USB.',
}
REASON = {LOCKED_STATE: 'not_unlocked_recently', NOT_UNLOCKED_SINCE_BOOT: 'not_unlocked_since_boot',
          UNREACHABLE: 'unreachable'}
ACTION = {LOCKED_STATE: 'Unlock {name} and keep it awake',
          NOT_UNLOCKED_SINCE_BOOT: 'Unlock {name}; it restarted and has not been unlocked since',
          UNREACHABLE: 'Wake and unlock {name}, and keep it on the same Wi-Fi network as this Mac'}
GAVE_UP = {
    LOCKED_STATE: '{name} stayed locked, and it refuses installs over the network until it is unlocked.',
    NOT_UNLOCKED_SINCE_BOOT: '{name} has not been unlocked since it restarted, so apps cannot be installed on it.',
    UNREACHABLE: '{name} could not be reached: it is asleep, off Wi-Fi or turned off.',
}
LOCKED_RETRY = 60  # a reachable device whose lockState still says locked is tried again this often


class Notices:
    """What one install step tells the person and the Manager about its device.

    One waiting notice per device, never one per retry: a plain line on the
    step's output, and a marker line (device_notice) that the executor turns
    into a ``waiting_for_device`` event and a CLI result entry. Marker lines also
    say when a device that was waited for is tried again (``device_ready``) and
    when it is waited for again, so the saved run shows a wait only while there
    is one. No desktop notification, popup or sound, in the CLI or the Manager window.
    """

    def __init__(self, transfer=None):
        self.transfer = transfer  # the activity record other windows read, or None
        self.announced = set()
        self.waiting_now = {}  # device: the state it is waited for in

    def stage(self, state, **facts):
        if self.transfer is not None:
            self.transfer.update(state=state, detail=facts.pop('detail', ''), **facts)

    def sent(self, count):
        """How much of the running copy has left the Mac, for the Transfers tab."""
        if self.transfer is not None:
            self.transfer.update(sent=count)

    @staticmethod
    def _line(kind, device, state, name, wait_seconds=0):
        from .device_notice import notice_line
        print(notice_line(kind, device=name, udid=device, reason=REASON[state],
                          action=ACTION[state].format(name=name), wait_seconds=int(wait_seconds)), flush=True)

    def waiting(self, device, state, wait_seconds, name=None):
        if device in self.waiting_now:
            return
        self.waiting_now[device] = state
        name = name or device_name(device)
        self.stage('waiting', detail=ACTION[state].format(name=name), device_name=name)
        if device not in self.announced:
            self.announced.add(device)
            then = (' Waiting up to ' + minutes(wait_seconds) + '.' if wait_seconds >= 1 else
                    ' Not waiting in this run; unlock it, then resume the run.')
            print('Unlock ' + name + ' to continue the install: ' + WHY[state] + then, flush=True)
        self._line('waiting_for_device', device, state, name, wait_seconds)

    def not_ready(self, device, state, name=None):
        self.waiting_now.pop(device, None)
        self._line('device_not_ready', device, state, name or device_name(device))

    def ready(self, device, name=None):
        """The waited-for device is back and is being tried again (only after a waiting notice)."""
        if device in self.waiting_now:
            self.stage('copying')
            self._line('device_ready', device, self.waiting_now.pop(device), name or device_name(device))


def minutes(seconds):
    count = max(1, round(seconds / 60))
    return str(count) + ' minute' + ('s' if count != 1 else '')


def device_name(device):
    """The device's own name from CoreDevice, or its ID when it is not listed."""
    try:
        row = ios_match(ios_devices(), device)
    except (DeviceUnavailable, ValueError):
        row = None
    name = ((row or {}).get('deviceProperties') or {}).get('name')
    return name if isinstance(name, str) and name.strip() else device


def ios_lock_state(device):
    """devicectl's passcodeRequired and unlockedSinceBoot for the device, or None when unreadable."""
    from .apple_devices import device_json
    try:
        state = device_json(['device', 'info', 'lockState', '--device', device], timeout=30)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None
    values = {key: state.get(key) for key in ('passcodeRequired', 'unlockedSinceBoot')}
    return values if all(isinstance(value, bool) for value in values.values()) else None


def ios_lock_check(device):
    """(state, name) after devicectl refused an install: a hint of what the device needs.

    The state is READY (reachable and unlocked), LOCKED_STATE, NOT_UNLOCKED_SINCE_BOOT
    or UNREACHABLE (not listed, tunnel unavailable, not booted, or no lock state).
    """
    try:
        row = ios_match(ios_devices(), device)
    except DeviceUnavailable:
        return UNREACHABLE, device
    name = ((row or {}).get('deviceProperties') or {}).get('name')
    name = name if isinstance(name, str) and name.strip() else device
    if row is None or (row.get('connectionProperties') or {}).get('tunnelState') == 'unavailable':
        return UNREACHABLE, name
    try:
        ios_ready(device, row)
    except DeviceUnavailable:
        return UNREACHABLE, name
    lock = ios_lock_state(device)
    if lock is None:
        return UNREACHABLE, name
    if not lock['unlockedSinceBoot']:
        return NOT_UNLOCKED_SINCE_BOOT, name
    return (LOCKED_STATE if lock['passcodeRequired'] else READY), name


def wait_for_unlock(device, limit, state, name, *, clock=time.monotonic, sleep=time.sleep):
    """Poll every UNLOCK_POLL seconds until the device should be tried again, or the limit passes.

    lockState is only a hint: a reachable device is tried again once it reports
    unlocked, and every LOCKED_RETRY seconds even when it does not. An unreachable
    one is not tried. Returns (READY, name) once unlocked, (RETRY, name) when it is time to
    try a device that still reports locked, or the state it was last in when the limit passes.
    """
    tried = clock()
    while clock() + UNLOCK_POLL <= limit:
        sleep(UNLOCK_POLL)
        state, name = ios_lock_check(device)
        if state == READY:
            return READY, name
        if state != UNREACHABLE and clock() - tried >= LOCKED_RETRY:
            return RETRY, name  # still says locked: try anyway, but it is still waited for
    return state, name


def gave_up(state, name, waited):
    action = 'Wake and unlock it' if state == UNREACHABLE else 'Unlock it'
    return (GAVE_UP[state].format(name=name) + (' Waited ' + minutes(waited) + ';' if waited >= 30 else '') +
            ' Nothing was installed. ' + action + ', then resume the run or retry the install.')


def coredevice_install(device, app, expected, previous=UNREAD, *, deadline=None, notices=None,
                       clock=time.monotonic, sleep=time.sleep, refresh=None):
    """Install over CoreDevice, picking up again when the connection drops part way.

    Wi-Fi tunnels to iPhones and iPads drop now and then during a long copy. The
    same bytes are installed in place, so after a drop the device is asked
    whether the app arrived anyway and, if not, the install runs again, within
    the time the planned step allows (the deadline, on the given clock). The app
    counts as arrived only when its version matches and it is a new installation
    (see replaced): installing the same bytes again keeps the app's data, so when
    in doubt it is copied again.

    A copy has no time limit of its own: it runs on while data reaches the device and
    is stopped once nothing has for a while (install_progress). That counts as a drop.

    A device that refuses the install until it is unlocked is not a drop. The
    step says once which device to unlock, waits as long as BUILD_MANAGER_DEVICE_WAIT
    allows (the full UNLOCK_WAIT when unset), and tries again when the device
    looks ready. If it stays locked, NotInstalled says so, unless an earlier
    interrupted copy left the outcome unclear. Any other failure is reported at once.

    Under a step that owns its slots (step_slots), a wait holds none of them: the wait for an
    unlock gives back the device too, so another install can use it meanwhile, and ``refresh``
    then reads the installed app again before the next copy. The wait for a dropped connection
    keeps the device, since part of this copy may be on it.
    """
    from . import step_slots
    from .apple_devices import device_json
    from .device_notice import device_wait
    from .install_progress import CopyWatch, Stalled
    deadline = clock() + INSTALL_BUDGET if deadline is None else deadline
    notices = notices or Notices()
    copies = drops = 0
    unclear = False  # an interrupted copy whose result could not be read back
    waiting_since = limit = None  # the wait for an unlock, from the first refusal
    while True:
        copies += 1
        remaining = deadline - clock()
        if copies > 1 and device not in notices.waiting_now:
            notices.stage('copying', attempt=copies, sent=0)
        try:
            device_json(['device', 'install', 'app', '--device', device, str(app)],
                        timeout=int(remaining), keep_errors=True,
                        watch=CopyWatch(device, app, report=notices.sent))
            return copies
        except (subprocess.CalledProcessError, Stalled) as error:
            stalled = isinstance(error, Stalled)
            if not stalled and refused(error):
                state, name = ios_lock_check(device)
                state = LOCKED_STATE if state == READY else state  # it just refused for that reason
                if limit is None:
                    waiting_since = clock()
                    limit = max(waiting_since, min(waiting_since + device_wait(os.environ, UNLOCK_WAIT),
                                                   deadline - RETRY_ROOM))
                notices.waiting(device, state, max(0, limit - clock()), name)
                with step_slots.waiting('Waiting for ' + name + ' to be unlocked or woken') as wait:
                    state, name = wait_for_unlock(device, limit, state, name, clock=clock, sleep=sleep)
                    wait.retake = state in (READY, RETRY)
                if state in (READY, RETRY):
                    if refresh is not None and step_slots.active():
                        # The device was free for others meanwhile: read what it holds now.
                        previous = refresh()
                    print('Trying the install on ' + name + ' again.', flush=True)
                    if state == READY:  # unlocked: the copy that follows is no longer a wait
                        notices.ready(device, name)
                    continue
                notices.not_ready(device, state, name)
                if unclear:
                    raise RuntimeError(GAVE_UP[state].format(name=name) + ' An earlier copy was interrupted; '
                                       'check whether the app was installed before retrying.') from error
                raise NotInstalled(gave_up(state, name, clock() - waiting_since)) from error
            left = deadline - clock()
            drops += 1
            if drops == INSTALL_ATTEMPTS or not (stalled or dropped(error)) or left < RETRY_ROOM:
                raise
            what = str(error) if stalled else 'The connection to ' + device + ' dropped during the install;'
        print(what + (' Checking the device before trying again.' if stalled else ' waiting for it to come back.'),
              file=sys.stderr, flush=True)
        with step_slots.waiting('Waiting for ' + device + ' to come back', keep_device=True) as wait:
            wait.retake = back = reconnected(device, deadline - RETRY_ROOM, clock, sleep, notices)
        if not back:
            raise RuntimeError('The connection to ' + device + ' dropped during the install and did not '
                                    'come back; check whether the app was installed before retrying.')
        try:
            installed = ios_installed(device, expected['bundleIdentifier'])
            if matches(installed, expected) and replaced(installed, previous):
                print('The app had finished installing on ' + device + ' before the connection dropped.',
                      file=sys.stderr, flush=True)
                return copies
        except (OSError, RuntimeError, subprocess.SubprocessError):
            unclear = True  # Installing the same bytes again is still safe.
        print('Installing on ' + device + ' again (attempt ' + str(drops + 1) + ' of ' +
              str(INSTALL_ATTEMPTS) + ').', file=sys.stderr, flush=True)


def tvos_ready(device):
    row = ios_match(ios_devices(), device)
    if row is None:
        raise DeviceUnavailable('Waiting for the paired Apple TV ' + device + '.')
    hardware = row.get('hardwareProperties') or {}
    if hardware.get('reality') == 'simulated' or hardware.get('platform', '').casefold() != 'tvos':
        raise ValueError('The selected destination is not a physical Apple TV.')
    return ios_ready(device, row)


def ios_install(device, package, bundle_id=None, *, platform='ios', deadline=None, notices=None,
                clock=time.monotonic, sleep=time.sleep, refresh=None):
    # Never held back for being locked: a locked device often takes the install.
    deadline = clock() + INSTALL_BUDGET if deadline is None else deadline
    transport, row = ('coredevice', tvos_ready(device)) if platform == 'tvos' else ios_transport(device)
    with TemporaryDirectory(prefix='build-manager-install-') as directory:
        app = extract_app(package, directory)
        expected = ios_identity(app, device, bundle_id, **({'platform': platform} if platform == 'tvos' else {}))
        if transport == 'legacy':
            minimum = plistlib.loads((app / 'Info.plist').read_bytes()).get('MinimumOSVersion', '0')
            from .legacy_ios import major
            if major(minimum) > major(row.get('ProductVersion')):
                raise ValueError('The app needs iOS ' + minimum + '; ' + device + ' runs iOS ' +
                                 str(row.get('ProductVersion')) + '.')
        previous = UNREAD if transport == 'legacy' else listed_before(device, expected['bundleIdentifier'])
        # The copy being replaced, so a later reconciliation can tell the new app from it.
        before = {} if transport == 'legacy' else dict(before=before_record(previous))
        yield dict(platform=platform, transport=transport, **expected, **before)
        if transport == 'legacy':
            from . import legacy_ios
            legacy_ios.install(device, app)
        else:
            coredevice_install(device, app, expected, previous, deadline=deadline, notices=notices,
                               clock=clock, sleep=sleep, refresh=refresh)
    if notices is not None:
        notices.stage('verifying')
    installed = verified_listing(device, expected['bundleIdentifier'], transport)
    if installed is None or any(installed.get(key) != value for key, value in expected.items()):
        raise RuntimeError('The installed app differs from the prepared package; installation is unverified.')
    if transport != 'legacy':
        release_delta_copies(expected['bundleIdentifier'])
    yield dict(installed={key: installed[key] for key in expected})


def release_delta_copies(bundle_id):
    """Drop CoreDevice's older stashed copies of this app; never fails the install."""
    from .coredevice_deltas import sweep
    try:
        outcome = sweep(bundles={bundle_id})
    except Exception as error:  # cleanup is best effort after a verified install
        outcome = dict(removed=[], skipped=[f'{type(error).__name__}: {error}'], regained=0)
    if outcome['removed']:
        print(f"Removed {len(outcome['removed'])} superseded CoreDevice copies of {bundle_id} "
              f"({outcome['regained'] / 1e9:.1f} GB).", file=sys.stderr, flush=True)
    for reason in outcome['skipped'][:3]:
        print('CoreDevice copies kept: ' + reason, file=sys.stderr, flush=True)


# Android -----------------------------------------------------------------

def adb():
    candidates = [os.environ.get('ANDROID_HOME'), os.environ.get('ANDROID_SDK_ROOT'),
                  str(Path.home() / 'Library/Android/sdk'), str(Path.home() / 'Android/Sdk')]
    for root in filter(None, candidates):
        path = Path(root) / 'platform-tools' / ('adb.exe' if os.name == 'nt' else 'adb')
        if path.is_file():
            return str(path)
    found = shutil.which('adb')
    if not found:
        raise ValueError('Android platform-tools (adb) are missing. Install the Android SDK or set ANDROID_HOME.')
    return found


def adb_run(*arguments, timeout=60):
    result = subprocess.run([adb(), *arguments], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[-500:] or 'adb failed.')
    return result.stdout


def _state(target):
    try:
        state = subprocess.run([adb(), '-s', target, 'get-state'], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return ''
    return state.stdout.strip() if not state.returncode else ''


def _serial(target):
    try:
        return adb_run('-s', target, 'shell', 'getprop', 'ro.serialno', timeout=20).strip()
    except (RuntimeError, subprocess.TimeoutExpired):
        return ''


def android_ready(device):
    """Return the adb target for a device serial: USB, or a paired wireless debugging endpoint."""
    if _state(device) == 'device':
        return device
    # Wireless debugging advertises paired devices over mDNS; connect and match the hardware serial.
    try:
        services = adb_run('mdns', 'services', timeout=20)
    except (RuntimeError, subprocess.TimeoutExpired):
        services = ''
    for line in services.splitlines():
        if device in line and '_adb-tls-connect' in line:
            endpoint = line.split()[-1]
            if re.fullmatch(r'[0-9A-Za-z.:\[\]-]+:\d+', endpoint):
                subprocess.run([adb(), 'connect', endpoint], capture_output=True, text=True, timeout=20)
    listed = adb_run('devices', timeout=20).splitlines()[1:]
    for target in (row.split()[0] for row in listed if row.strip().endswith('device')):
        if target != device and _serial(target) == device:
            return target
    raise DeviceUnavailable('Waiting for Android device ' + device +
                            ' (connect it by USB or turn on wireless debugging, and allow debugging).')


def apk_identity(package):
    """Read the package name and version from the APK's manifest with aapt2 when available."""
    sdk = os.environ.get('ANDROID_HOME') or os.environ.get('ANDROID_SDK_ROOT') or str(Path.home() / 'Library/Android/sdk')
    tools = sorted(Path(sdk).glob('build-tools/*/aapt2'))
    if not tools:
        return {}
    output = subprocess.check_output([str(tools[-1]), 'dump', 'badging', str(package)], text=True)
    match = re.search(r"package: name='([^']+)' versionCode='([^']*)' versionName='([^']*)'", output)
    return dict(packageName=match[1], versionCode=match[2], versionName=match[3]) if match else {}


def android_install(device, package, package_name=None):
    if not zipfile.is_zipfile(package) or Path(package).suffix != '.apk':
        raise ValueError('Expected an APK.')
    target = android_ready(device)
    expected = apk_identity(package)
    if package_name and expected.get('packageName', package_name) != package_name:
        raise ValueError('The APK package name is not ' + package_name + '.')
    name = package_name or expected.get('packageName')
    yield dict(platform='android', connection=target, **expected)
    # Exact reviewed bytes: no uninstall, downgrade or re-signing; a signer mismatch stops here.
    # adb reports nothing to follow, so a large app gets longer instead.
    from .install_progress import size_limit
    adb_run('-s', target, 'install', '-r', str(package), timeout=size_limit(Path(package).stat().st_size))
    installed = {}
    if name:
        dump = adb_run('-s', target, 'shell', 'dumpsys', 'package', name)
        code = re.search(r'versionCode=(\d+)', dump)
        if not code or expected.get('versionCode') and code[1] != expected['versionCode']:
            raise RuntimeError('The installed app version differs from the prepared APK; installation is unverified.')
        installed = dict(packageName=name, versionCode=code[1])
    yield dict(installed=installed)


# Opening after install ------------------------------------------------------
# Only for devices whose catalog entry says "open after install = yes".

def ios_open(device, bundle_id):
    transport, _ = ios_transport(device)
    if transport == 'legacy':
        raise RuntimeError('apps cannot be opened from the Mac on iOS 16 and older; open it on the device')
    from .apple_devices import device_json
    device_json(['device', 'process', 'launch', '--device', device, bundle_id], timeout=60)


def android_open(device, package_name):
    adb_run('-s', android_ready(device), 'shell', 'monkey', '-p', package_name,
            '-c', 'android.intent.category.LAUNCHER', '1')


# Commands ----------------------------------------------------------------

def install(platform, device, package, receipt, identity=None, open_app=False, budget=INSTALL_BUDGET, sha256=None):
    """Install one package and record it, live, where every Manager window can see it."""
    from . import activity
    device, package = checked_device(device), Path(package)
    transfer = activity.Record(activity.TRANSFERS, state='preparing', device=device, platform=platform,
                               package=package.name, size=_size(package), app=identity or '',
                               project=os.environ.get('BUILD_MANAGER_PROJECT', ''),
                               operation_id=os.environ.get('BUILD_MANAGER_OPERATION_ID', ''),
                               parent=os.environ.get('BUILD_MANAGER_TRANSFER', ''))
    try:
        record = _install(platform, device, package, receipt, identity, open_app, budget, sha256, transfer)
    except BaseException as error:
        transfer.close(keep=True, state='not_installed' if isinstance(error, (NotInstalled, DeviceUnavailable)) else
                       'failed', detail=failure_text(error))
        raise
    transfer.close(keep=True, state='installed', detail='')
    return record


def _size(package):
    try:
        return package.stat().st_size if package.is_file() else 0
    except OSError:
        return 0


def failure_text(error):
    """One readable line: the tool's own last error line for a failed command, else the message."""
    if isinstance(error, subprocess.CalledProcessError):
        lines = [line.strip() for line in str(error.stderr or '').splitlines() if line.strip()]
        named = [line for line in lines if line.startswith('ERROR')]
        return (named or lines[-1:] or ['The install command failed (exit code ' + str(error.returncode) + ').'])[0][:500]
    if isinstance(error, KeyboardInterrupt):
        return 'Stopped before it finished.'
    return (str(error) or type(error).__name__)[:500]


def _install(platform, device, package, receipt, identity, open_app, budget, sha256, transfer):
    from . import step_slots
    clock = step_slots.clock  # time queued for a slot is not part of the budget
    deadline = clock() + budget
    notices = Notices(transfer)
    receipt = Path(receipt)
    if sha256 and file_sha256(package) != sha256:
        raise ValueError('The package changed since it was chosen; nothing was installed.')
    attempt = receipt.with_name(receipt.stem + '.attempt.json')
    if receipt.exists() or attempt.exists():
        raise ValueError('Reconcile the recorded installation on ' + device + ' before retrying.')
    record = {}

    def refresh():
        """After a wait that left the device to others: read the app again and record it."""
        previous = listed_before(device, record['bundleIdentifier'])
        record['before'] = before_record(previous)
        write_json(attempt, dict(record, status='unknown'))
        return previous
    if platform == 'android':
        steps = android_install(device, package, identity)
    else:
        steps = ios_install(device, package, identity, platform=platform, deadline=deadline, notices=notices,
                            clock=clock, refresh=refresh)
    # The first yield follows every read-only check; record the attempt before installing.
    try:
        prepared = next(steps)
    except DeviceUnavailable as error:
        if platform != 'android':
            notices.not_ready(device, UNREACHABLE)
        raise NotInstalled(str(error) + ' Nothing was installed.') from error
    record.update(schema=1, device=device, package=str(package), package_sha256=file_sha256(package), **prepared,
                  operation=os.environ.get('BUILD_MANAGER_OPERATION_ID'))
    if platform != 'android':
        from .latest_install import package_facts
        expires = package_facts(package).get('expires')
        if expires:
            record['profile_expires'] = expires  # when this copy stops opening
    write_json(attempt, dict(record, status='unknown'))
    transfer.update(state='copying', app=record.get('bundleIdentifier') or record.get('packageName') or identity or '',
                    version=str(record.get('version') or record.get('versionName') or ''),
                    build=str(record.get('bundleVersion') or record.get('versionCode') or ''))
    try:
        record.update(next(steps))
    except NotInstalled:
        attempt.unlink()  # The device refused every copy: nothing to reconcile before the next try.
        raise
    write_json(receipt, dict(record, status='installed'))
    attempt.unlink()
    print('Installed on ' + device + '.', flush=True)
    if open_app:
        name = record.get('bundleIdentifier') or record.get('packageName') or identity
        try:
            if not name:
                raise ValueError('the app identifier is unknown')
            (android_open if platform == 'android' else ios_open)(device, name)
            print('Opened the app on ' + device + '.', flush=True)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            # The install itself succeeded and is recorded.
            print('Installed, but the app could not be opened on ' + device + ': ' + str(error), file=sys.stderr, flush=True)
    return record


def reconcile(platform, device, package, receipt, identity=None):
    """Settle an install whose outcome is unknown, without installing anything.

    Returns ``passed`` only with proof that this package's app replaced the copy that was
    there before (its version matches and the device gave it a new bundle folder, see
    ``replaced``), and records the receipt. Anything less returns ``not-performed``, so the
    step installs again: the same bytes are installed in place and the app keeps its data.
    The unknown attempt record is kept beside the receipt as evidence either way.
    """
    device, package, receipt = checked_device(device), Path(package), Path(receipt)
    attempt = receipt.with_name(receipt.stem + '.attempt.json')
    digest = file_sha256(package)
    if receipt.exists():
        record = json.loads(receipt.read_text())
        if record.get('status') == 'installed' and record.get('package_sha256') == digest:
            return dict(status='passed', evidence='The install finished and wrote its receipt.', receipt=str(receipt))
        raise ValueError('The install receipt on ' + device + ' does not match this package; review it by hand.')
    if not attempt.exists():
        return dict(status='not-performed', evidence='No install was started on ' + device + '.')
    record = json.loads(attempt.read_text())
    if record.get('package_sha256') != digest or record.get('device') != device:
        raise ValueError('The recorded install on ' + device + ' was for another package; review it by hand.')
    evidence, installed = 'The install was not confirmed; it will run again (same app, data kept).', None
    expected = {key: record.get(key) for key in ('bundleIdentifier', 'version', 'bundleVersion')}
    if platform in ('ios', 'tvos') and record.get('transport') == 'coredevice' and all(expected.values()):
        previous = before_listing(record.get('before'))
        try:
            listed = ios_installed(device, expected['bundleIdentifier'])
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            listed, evidence = None, ('The device could not list its apps; the install will run again '
                                      '(same app, data kept).')
        if matches(listed, expected) and replaced(listed, previous):
            installed = listed
        elif listed is not None and previous is UNREAD:
            evidence = ('The app\'s version matches, but the attempt did not record the copy it replaced, '
                        'so it may be the earlier build; the install will run again (same app, data kept).')
    kept = attempt.with_name(receipt.stem + '.attempt-' + str(record.get('operation') or 'unknown') + '.json')
    os.replace(attempt, kept)
    if installed is None:
        return dict(status='not-performed', evidence=evidence, attempt=str(kept))
    record.update(status='installed', installed={key: installed[key] for key in expected},
                  reconciled=dict(attempt=str(kept), url=installed.get('url')))
    write_json(receipt, record)
    return dict(status='passed', evidence='The new app was found on ' + device + ' in a new bundle folder.',
                receipt=str(receipt), attempt=str(kept))


def arguments_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('ready', 'install', 'reconcile'))
    parser.add_argument('platform', choices=('ios', 'tvos', 'android'))
    parser.add_argument('--device', required=True)
    parser.add_argument('--package', type=Path)
    parser.add_argument('--receipt', type=Path)
    parser.add_argument('--bundle-id', help='Expected iOS bundle ID')
    parser.add_argument('--package-name', help='Expected Android package name')
    parser.add_argument('--sha256', help='Install only if the package still has this SHA-256')
    parser.add_argument('--open', action='store_true', help='Open the app once it is installed and verified')
    parser.add_argument('--budget', type=int, default=INSTALL_BUDGET,
                        help='Seconds the install may take, waits for an unlock included; '
                             'keep it under the planned step timeout')
    return parser


def main(argv=None):
    parser = arguments_parser()
    args = parser.parse_args(argv)
    device = checked_device(args.device)
    if args.action == 'ready':
        {'ios': ios_ready, 'tvos': tvos_ready, 'android': android_ready}[args.platform](device)
        print('Device is available: ' + device, flush=True)
        return 0
    if not args.package or not args.receipt:
        parser.error(args.action + ' needs --package and --receipt.')
    identity = args.package_name if args.platform == 'android' else args.bundle_id
    if args.action == 'reconcile':
        print(json.dumps(reconcile(args.platform, device, args.package, args.receipt, identity)), flush=True)
        return 0
    from . import step_slots
    # Under a step that handed over its slots, hold them only while working, not while waiting.
    step_slots.start()
    try:
        install(args.platform, device, args.package, args.receipt,
                args.package_name if args.platform == 'android' else args.bundle_id, open_app=args.open,
                budget=args.budget, sha256=args.sha256)
    finally:
        step_slots.stop()
    return 0


def command(argv=None):
    """Run main() and turn its failures into the planned step's exit codes."""
    try:
        return main(argv)
    except DeviceUnavailable as error:
        print(str(error), file=sys.stderr)
        return UNAVAILABLE
    except NotInstalled as error:
        print(str(error), file=sys.stderr)
        return NOT_INSTALLED
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(command())
