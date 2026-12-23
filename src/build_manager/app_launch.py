# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Open a build a run retained: on this Mac, in an iOS Simulator or Android emulator, or on Linux or Windows.

A run's passed steps retain their output files. ``launchables`` reads those
records and recognises the packages it can open from their contents, so
projects declare nothing new:

* a ZIP holding one macOS ``.app`` (``Foo.app/Contents/Info.plist``) opens on a Mac;
* a ZIP or IPA holding one iOS Simulator ``.app`` installs into an iOS Simulator;
* an ``.apk`` installs into an Android emulator;
* an ``.exe`` (or a ZIP holding one) runs on Windows, and an ``.AppImage``, ELF
  executable or ZIP holding one runs on Linux.

A build for another operating system is listed with the reason it cannot open
here: the Manager starts no virtual machine to show a build. Device builds
(``iphoneos``) are not listed; device installation is a reviewed delivery.

``launch`` checks the retained file against its recorded SHA-256, unpacks or
copies it into the Manager's launch cache (the newest ``KEEP`` builds stay),
then opens it. Test infrastructure is never borrowed: iOS builds go only to
Xcode's own default simulators that no ledger record claims (so never a shared
pool slot or a project's simulator), and Android builds go only to emulators
whose AVD is not a Manager test emulator (``build-manager-…``). Nothing is
uninstalled, erased or re-signed; a conflicting installed app is reported.

Headless: no Qt, no project imports. ``build-manager launch`` is its CLI.
"""
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shutil
import subprocess
import sys
import time
import zipfile

KEEP = 5
TARGETS = {
    'macos': 'This Mac',
    'ios-simulator': 'iOS Simulator',
    'android-emulator': 'Android Emulator',
    'linux': 'Linux',
    'windows': 'Windows',
}
TEST_EMULATOR_PREFIX = 'build-manager-'
_APP_PLIST = re.compile(r'(?:[^/]+/)?([^/]+\.app)/(Contents/)?Info\.plist')
_EXE = re.compile(r'(?:[^/]+/)?[^/]+\.exe', re.IGNORECASE)
_MAX_PLIST = 4 * 1024 * 1024
_detected = {}


class LaunchError(RuntimeError):
    """The build cannot be opened; the message says why and what to do."""


@dataclass(frozen=True)
class Launchable:
    step: str           # the step that retained the file
    path: str           # the retained copy in the run's folder
    name: str           # the file's original name
    sha256: str
    target: str         # a TARGETS key
    title: str          # the app's display name
    entry: str = ''     # the app or program inside an archive
    bundle_id: str = ''
    minimum_os: str = ''
    families: tuple = ()  # UIDeviceFamily values for iOS apps
    issue: str = ''     # why it cannot open on this host; '' when it can
    script: bool = False  # a launch script in the checkout, not a retained build

    @property
    def available(self):
        return not self.issue

    @property
    def where(self):
        return TARGETS[self.target]

    def label(self):
        """'Open Foo in iOS Simulator' or 'Launch Foo on this Mac', for menus and buttons."""
        if self.script:
            return 'Launch ' + self.title + ' from its checkout'
        if self.target in ('ios-simulator', 'android-emulator'):
            return 'Open ' + self.title + ' in ' + self.where
        return 'Launch ' + self.title + ' on ' + ('this Mac' if self.target == 'macos' else self.where)


def action_label(target):
    """The short label a workflow card's button shows."""
    return {'ios-simulator': 'Open in Simulator', 'android-emulator': 'Open in Emulator'}.get(target, 'Launch app')


# Recognising packages --------------------------------------------------------

def _plist(data):
    try:
        value = plistlib.loads(data)
    except (ValueError, plistlib.InvalidFileException):
        return {}
    return value if isinstance(value, dict) else {}


def _title(info, fallback):
    for key in ('CFBundleDisplayName', 'CFBundleName', 'CFBundleExecutable'):
        value = info.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:80]
    return fallback


def _elf(head):
    return head[:4] == b'\x7fELF'


def _classify_zip(path, stem):
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        apps = {}
        for info in infos:
            match = _APP_PLIST.fullmatch(info.filename)
            if match and info.file_size <= _MAX_PLIST:
                apps.setdefault(info.filename.rsplit('/Info.plist', 1)[0].removesuffix('/Contents'),
                                (info, bool(match[2])))
        if len(apps) == 1:
            entry, (info, mac) = next(iter(apps.items()))
            values = _plist(archive.read(info))
            platforms = [str(value).lower() for value in values.get('CFBundleSupportedPlatforms', ())]
            platform = str(values.get('DTPlatformName', '')).lower()
            if mac and (not platforms or 'macosx' in platforms):
                return dict(target='macos', title=_title(values, stem), entry=entry,
                            bundle_id=str(values.get('CFBundleIdentifier', '')),
                            minimum_os=str(values.get('LSMinimumSystemVersion', '')))
            if not mac and (platform == 'iphonesimulator' or 'iphonesimulator' in platforms):
                families = tuple(value for value in values.get('UIDeviceFamily', ()) if type(value) is int)
                return dict(target='ios-simulator', title=_title(values, stem), entry=entry,
                            bundle_id=str(values.get('CFBundleIdentifier', '')),
                            minimum_os=str(values.get('MinimumOSVersion', '')), families=families)
            return None
        if apps:
            return None
        programs = [info for info in infos if not info.is_dir() and _EXE.fullmatch(info.filename)]
        if len(programs) == 1:
            return dict(target='windows', title=PurePosixPath(programs[0].filename).stem, entry=programs[0].filename)
        executables = [info for info in infos if not info.is_dir() and info.filename.count('/') <= 1
                       and (info.external_attr >> 16) & 0o111]
        found = []
        for info in executables[:20]:
            with archive.open(info) as member:
                if _elf(member.read(4)) or info.filename.endswith('.AppImage'):
                    found.append(info)
        if len(found) == 1:
            return dict(target='linux', title=PurePosixPath(found[0].filename).name, entry=found[0].filename)
    return None


def classify(path, name=None):
    """What a package is and where it opens, or None when it is not an app this module opens."""
    path = Path(path)
    name = name or path.name
    stem = PurePosixPath(name).stem
    suffix = PurePosixPath(name).suffix.lower()
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_size, stat.st_mtime_ns, name)
    if key in _detected:
        return _detected[key]
    found = None
    try:
        if suffix == '.apk':
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as archive:
                    if 'AndroidManifest.xml' in archive.namelist():
                        found = dict(target='android-emulator', title=stem)
        elif suffix == '.exe':
            with path.open('rb') as file:
                if file.read(2) == b'MZ':
                    found = dict(target='windows', title=stem)
        elif suffix in ('.zip', '.ipa'):
            if zipfile.is_zipfile(path):
                found = _classify_zip(path, stem)
        elif suffix not in ('.json', '.xml', '.log', '.txt', '.dsym', '.wav', '.png'):
            with path.open('rb') as file:
                if _elf(file.read(4)) or suffix == '.appimage':
                    found = dict(target='linux', title=stem)
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError, EOFError):
        found = None
    if len(_detected) > 512:
        _detected.clear()
    _detected[key] = found
    return found


def host_issue(target, platform=None):
    """'' when this host can open a build for target, else why not."""
    platform = platform or sys.platform
    if target == 'macos':
        return '' if platform == 'darwin' else 'Built for macOS. Open it on a Mac.'
    if target == 'ios-simulator':
        if platform != 'darwin':
            return 'iOS Simulator builds open on a Mac with Xcode.'
        return '' if shutil.which('xcrun') else 'Install Xcode to open iOS Simulator builds.'
    if target == 'android-emulator':
        try:
            android_tools()
        except LaunchError as error:
            return str(error)
        return ''
    if target == 'linux':
        return '' if platform.startswith('linux') else (
            'Built for Linux. Open it on a Linux machine; the Manager does not start a virtual machine to show it.')
    if target == 'windows':
        return '' if platform == 'win32' else (
            'Built for Windows. Open it on a Windows PC; the Manager does not start a virtual machine to show it.')
    return 'Unknown launch target.'


def _retained_path(value, evidence_root):
    path = Path(value)
    if evidence_root is not None and not path.is_absolute():
        path = Path(evidence_root) / path
    if not path.is_file() and evidence_root is not None:
        # A moved results folder keeps its artifacts beside result.json.
        moved = Path(evidence_root) / 'artifacts' / path.name
        if moved.is_file():
            return moved
    return path


def launchables(phases, evidence_root=None, *, platform=None):
    """Every build the given run step records can open, in step order, one per distinct file.

    ``phases`` are result.json step rows (or live RunState facts). Only passed
    steps' plain files count; reports and logs never do.
    """
    found, seen = [], set()
    issues = {}
    for row in phases:
        if not isinstance(row, dict) or row.get('status') != 'passed':
            continue
        for artifact in row.get('artifacts') or ():
            if not isinstance(artifact, dict) or artifact.get('kind', 'file') != 'file':
                continue
            digest = str(artifact.get('sha256', ''))
            if not artifact.get('path') or digest in seen:
                continue
            path = _retained_path(artifact['path'], evidence_root)
            name = PurePosixPath(str(artifact.get('original_path') or path).replace('\\', '/')).name
            kind = classify(path, name)
            if kind is None:
                continue
            seen.add(digest)
            target = kind['target']
            if target not in issues:
                issues[target] = host_issue(target, platform)
            found.append(Launchable(step=str(row.get('id', '')), path=str(path), name=name, sha256=digest,
                                    issue=issues[target], **kind))
    return found


# Launch cache ------------------------------------------------------------------

def launch_directory():
    from .registry import cache_directory
    return cache_directory() / 'launches'


def _extract(item, source, folder):
    if source.suffix.lower() in ('.zip', '.ipa') and zipfile.is_zipfile(source):
        if sys.platform == 'darwin':
            # ditto keeps bundle symlinks and permissions; the copy is local, not quarantined.
            subprocess.run(['/usr/bin/ditto', '-x', '-k', '--norsrc', '--noextattr', '--noqtn',
                            str(source), str(folder)], check=True, capture_output=True, timeout=1800)
            return
        with zipfile.ZipFile(source) as archive:
            for info in archive.infolist():
                target = Path(archive.extract(info, folder))
                mode = (info.external_attr >> 16) & 0o777
                if mode and os.name != 'nt' and not info.is_dir():
                    target.chmod(mode)
        return
    destination = folder / item.name
    shutil.copy2(source, destination)
    if item.target == 'linux' and os.name != 'nt':
        destination.chmod(destination.stat().st_mode | 0o111)


def prepared_copy(item, *, directory=None, keep=KEEP):
    """The unpacked or copied build in the launch cache, reused when it is already there."""
    from .locking import workspace_lock
    root = Path(directory) if directory else launch_directory()
    if not re.fullmatch(r'[0-9a-f]{64}', item.sha256):
        raise LaunchError('The retained file has no recorded SHA-256; it cannot be verified.')
    key = item.sha256[:24]
    folder = root / key
    with workspace_lock(root / 'launches.lock', timeout=600):
        ready = folder / '.ready'
        if not ready.is_file():
            source = Path(item.path)
            if not source.is_file():
                raise LaunchError(item.name + ' is no longer in the run folder.')
            from commonUtils.runtime.streams import file_sha256
            if file_sha256(source) != item.sha256:
                raise LaunchError(item.name + ' differs from the file the run recorded; it was not opened.')
            partial = root / (key + '.partial')
            shutil.rmtree(partial, ignore_errors=True)
            partial.mkdir(parents=True)
            try:
                _extract(item, source, partial)
                (partial / '.ready').write_text(item.sha256 + '\n', encoding='utf-8')
                shutil.rmtree(folder, ignore_errors=True)
                os.replace(partial, folder)
            except BaseException:
                shutil.rmtree(partial, ignore_errors=True)
                raise
        ready.touch()
        _prune(root, keep, folder)
    entry = folder / (item.entry or item.name)
    if not entry.exists():
        raise LaunchError('The unpacked build has no ' + (item.entry or item.name) + '.')
    return entry


def _prune(root, keep, current):
    rows = []
    for folder in root.iterdir():
        if folder == current or not folder.is_dir():
            continue
        try:
            rows.append(((folder / '.ready').stat().st_mtime, folder))
        except OSError:
            if folder.name.endswith('.partial'):
                continue    # another launch may own it under the same lock later
            rows.append((0, folder))
    rows.sort(reverse=True)
    for _, folder in rows[max(0, keep - 1):]:
        shutil.rmtree(folder, ignore_errors=True)


# macOS, Linux and Windows ---------------------------------------------------------

def _detached(argv, cwd):
    options = dict(cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.name == 'nt':
        options['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options['start_new_session'] = True
    return subprocess.Popen(argv, **options)


def _launch_mac(item, progress):
    app = prepared_copy(item)
    progress('Opening ' + item.title + '…')
    result = subprocess.run(['/usr/bin/open', str(app)], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise LaunchError('macOS could not open ' + item.title + ': ' + (result.stderr.strip()[-400:] or 'no reason given.'))
    return 'Opened ' + item.title + ' on this Mac.'


def _launch_program(item, progress):
    program = prepared_copy(item)
    progress('Starting ' + item.title + '…')
    process = _detached([str(program)], program.parent)
    time.sleep(.5)
    if process.poll() not in (None, 0):
        raise LaunchError(item.title + ' exited at once with code ' + str(process.returncode) + '.')
    return 'Started ' + item.title + ' on this ' + ('PC' if item.target == 'windows' else 'machine') + '.'


# iOS Simulator ---------------------------------------------------------------------

def _version(text):
    return tuple(int(part) for part in re.findall(r'\d+', str(text)))


def simulator_candidates(item, devices, defaults):
    """Xcode-default iOS simulators that fit the app, best first: booted, then most recently used."""
    wanted = 'iPhone' if not item.families or 1 in item.families else 'iPad'
    minimum = _version(item.minimum_os)
    rows = []
    for runtime, entries in devices.items():
        if '.SimRuntime.iOS-' not in runtime:
            continue
        version = _version(runtime.rsplit('iOS-', 1)[-1])
        if version < minimum:
            continue
        for row in entries:
            udid = str(row.get('udid', '')).upper()
            if (row.get('isAvailable') and udid in defaults
                    and wanted in str(row.get('deviceTypeIdentifier', '')).rsplit('.', 1)[-1]):
                rows.append(dict(row, runtime=runtime, version=version))
    return sorted(rows, key=lambda row: (row.get('state') == 'Booted', str(row.get('lastUsedAt', '')),
                                         row['version']), reverse=True)


def _user_simulators():
    """UDIDs of Xcode's default simulators that no Manager ledger record claims."""
    from .simulator_ledger import SimulatorLedger, devices_directory, owner_index, xcode_default_udids
    try:
        recorded, pending = owner_index(SimulatorLedger().records())
    except (OSError, ValueError) as error:
        raise LaunchError('The simulator ledger is unreadable, so a test simulator could be borrowed: ' + str(error)) from None
    return xcode_default_udids(devices_directory()) - set(recorded), set(pending)


def _launch_simulator(item, progress):
    from .apple_simulators import AppleSimulators
    if not item.bundle_id:
        raise LaunchError('The app has no bundle identifier.')
    app = prepared_copy(item)
    client = AppleSimulators()
    progress('Choosing a simulator…')
    defaults, pending_names = _user_simulators()
    try:
        devices = client.devices()['devices']
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise LaunchError('The iOS Simulator service is unavailable: ' + str(error)) from None
    rows = [row for row in simulator_candidates(item, devices, defaults) if row.get('name') not in pending_names]
    if not rows:
        kind = 'iPhone' if not item.families or 1 in item.families else 'iPad'
        raise LaunchError(f'No Xcode {kind} simulator' + (f' on iOS {item.minimum_os} or later' if item.minimum_os else '') +
                          ' is available. Add one in Xcode › Window › Devices and Simulators.')
    device = rows[0]
    udid, name = device['udid'], device['name']
    runtime = '.'.join(map(str, device['version']))
    if device.get('state') != 'Booted':
        progress('Starting the ' + name + ' simulator…')
        client.boot(udid)
    subprocess.run(['/usr/bin/open', '-a', 'Simulator', '--args', '-CurrentDeviceUDID', udid],
                   capture_output=True, timeout=60)
    progress('Installing ' + item.title + ' on ' + name + '…')
    try:
        client.invoke('install', udid, str(app), timeout=600)
        progress('Opening ' + item.title + '…')
        client.invoke('launch', udid, item.bundle_id, timeout=120)
    except RuntimeError as error:
        raise LaunchError(str(error)) from None
    return f'Opened {item.title} in the {name} simulator (iOS {runtime}).'


# Android emulator ------------------------------------------------------------------

def android_tools():
    """(adb, emulator) from the Android SDK, or LaunchError naming what is missing."""
    suffix = '.exe' if os.name == 'nt' else ''
    roots = [os.environ.get('ANDROID_HOME'), os.environ.get('ANDROID_SDK_ROOT'),
             str(Path.home() / 'Library/Android/sdk'), str(Path.home() / 'Android/Sdk'),
             str(Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'Android/Sdk')]
    for root in filter(None, roots):
        adb = Path(root) / 'platform-tools' / ('adb' + suffix)
        emulator = Path(root) / 'emulator' / ('emulator' + suffix)
        if adb.is_file() and emulator.is_file():
            return adb, emulator
    raise LaunchError('Install the Android SDK platform-tools and Emulator (Android Studio › SDK Manager) '
                      'to open Android builds.')


def _adb(adb, *arguments, timeout=60):
    try:
        result = subprocess.run([str(adb), *arguments], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise LaunchError('adb did not answer: ' + ' '.join(arguments[:3])) from None
    if result.returncode:
        raise LaunchError((result.stderr or result.stdout).strip()[-500:] or 'adb failed.')
    return result.stdout


def running_emulators(adb):
    """{serial: AVD name} for every emulator adb reaches. Physical devices are never listed."""
    rows = {}
    for line in _adb(adb, 'devices', timeout=20).splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith('emulator-') and parts[1] == 'device':
            try:
                name = _adb(adb, '-s', parts[0], 'emu', 'avd', 'name', timeout=10).splitlines()[0].strip()
            except (LaunchError, IndexError):
                name = ''
            rows[parts[0]] = name
    return rows


def avd_home():
    if os.environ.get('ANDROID_AVD_HOME'):
        return Path(os.environ['ANDROID_AVD_HOME'])
    if os.environ.get('ANDROID_USER_HOME'):
        return Path(os.environ['ANDROID_USER_HOME']) / 'avd'
    return Path.home() / '.android/avd'


def user_avds(emulator):
    """The user's AVDs, most recently used first; Manager test emulators are left out."""
    output = subprocess.run([str(emulator), '-list-avds'], capture_output=True, text=True, timeout=60).stdout
    names = [line.strip() for line in output.splitlines()
             if re.fullmatch(r'[A-Za-z0-9._-]+', line.strip()) and not line.strip().startswith(TEST_EMULATOR_PREFIX)]

    def used(name):
        try:
            return (avd_home() / (name + '.avd')).stat().st_mtime
        except OSError:
            return 0
    return sorted(names, key=used, reverse=True)


def _start_emulator(adb, emulator, name, progress):
    from .locking import workspace_lock
    from .registry import config_directory
    progress('Starting the ' + name + ' emulator…')
    before = set(running_emulators(adb))
    log = launch_directory() / 'emulator.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    # Test emulators reserve console ports under this lock; wait for this one to register first.
    with workspace_lock(config_directory() / 'locks/android-emulator-ports.lock', timeout=600):
        with log.open('w') as output:
            options = dict(stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
            if os.name == 'nt':
                options['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                options['start_new_session'] = True
            process = subprocess.Popen([str(emulator), '-avd', name], **options)
        deadline = time.monotonic() + 120
        serial = None
        while serial is None:
            if process.poll() is not None:
                raise LaunchError('The ' + name + ' emulator stopped while starting; see ' + str(log) + '.')
            if time.monotonic() > deadline:
                raise LaunchError('The ' + name + ' emulator did not appear in adb within two minutes.')
            time.sleep(1)
            serial = next((key for key, value in running_emulators(adb).items()
                           if key not in before and value == name), None)
    return serial


def _wait_booted(adb, serial, progress, timeout=300):
    progress('Waiting for Android to finish starting…')
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if _adb(adb, '-s', serial, 'shell', 'getprop', 'sys.boot_completed', timeout=10).strip() == '1':
                return
        except LaunchError:
            pass
        time.sleep(2)
    raise LaunchError('Android did not finish starting on ' + serial + ' within five minutes.')


def _apk_package(adb, apk):
    sdk = Path(adb).parent.parent
    tools = sorted(sdk.glob('build-tools/*/aapt2' + ('.exe' if os.name == 'nt' else '')), key=lambda path: _version(path.parent.name))
    if not tools:
        raise LaunchError('Install Android SDK build-tools (aapt2) so the app can be found after installation.')
    output = subprocess.run([str(tools[-1]), 'dump', 'badging', str(apk)], capture_output=True, text=True, timeout=120).stdout
    match = re.search(r"package: name='([^']+)'", output)
    if not match:
        raise LaunchError('The APK manifest has no package name.')
    return match[1]


def _launch_android(item, progress):
    adb, emulator = android_tools()
    apk = prepared_copy(item)
    package = _apk_package(adb, apk)
    running = {serial: name for serial, name in running_emulators(adb).items()
               if not name.startswith(TEST_EMULATOR_PREFIX)}
    if running:
        serial, name = next(iter(sorted(running.items())))
    else:
        names = user_avds(emulator)
        if not names:
            raise LaunchError('No Android emulator is set up. Create one in Android Studio › Device Manager.')
        name = names[0]
        serial = _start_emulator(adb, emulator, name, progress)
    _wait_booted(adb, serial, progress)
    progress('Installing ' + item.title + ' on ' + (name or serial) + '…')
    try:
        _adb(adb, '-s', serial, 'install', '-r', str(apk), timeout=600)
    except LaunchError as error:
        text = str(error)
        if 'UPDATE_INCOMPATIBLE' in text or 'signatures do not match' in text.lower():
            raise LaunchError(f'{package} is already installed on {name or serial} with a different signature. '
                              'Uninstall it there to open this build; the Manager does not remove apps or their data.') from None
        if 'NO_MATCHING_ABIS' in text:
            raise LaunchError(item.title + ' has no native code for this emulator\'s processor.') from None
        raise
    progress('Opening ' + item.title + '…')
    _adb(adb, '-s', serial, 'shell', 'monkey', '-p', package, '-c', 'android.intent.category.LAUNCHER', '1')
    return f'Opened {item.title} in the {name or serial} emulator.'


# Entry points -----------------------------------------------------------------------

# Checkout launch scripts ------------------------------------------------------------

# LaunchFoo_MAC.command, LaunchFoo_WIN.bat, LaunchFoo_LINUX_UV.sh; a bare Launch.command is a Mac script.
_SCRIPT = re.compile(r'Launch[A-Za-z0-9 ._-]*?(?:_(MAC|WIN|LINUX)[A-Za-z0-9_]*)?\.(command|bat|cmd|sh)', re.IGNORECASE)
_SCRIPT_HOSTS = {'MAC': 'macos', 'WIN': 'windows', 'LINUX': 'linux'}
_TERMINALS = (('x-terminal-emulator', '-e'), ('gnome-terminal', '--'), ('konsole', '-e'), ('xterm', '-e'))


def _script_target(name):
    match = _SCRIPT.fullmatch(name)
    if not match:
        return None
    suffix = match[2].lower()
    if match[1]:
        target = _SCRIPT_HOSTS[match[1].upper()]
        fits = {'macos': ('command', 'sh'), 'windows': ('bat', 'cmd'), 'linux': ('sh',)}[target]
        return target if suffix in fits else None
    return {'command': 'macos', 'bat': 'windows', 'cmd': 'windows'}.get(suffix)


def checkout_launchers(root, title, *, platform=None):
    """The checkout's own launch scripts for this host's system, such as LaunchFoo_MAC.command.

    They start the app from the checkout's current source, not from a saved
    build. Scripts for other systems are left out: they say nothing new here.
    """
    platform = platform or sys.platform
    host = 'macos' if platform == 'darwin' else 'windows' if platform == 'win32' else 'linux'
    try:
        entries = sorted(Path(root).iterdir())
    except OSError:
        return []
    found = []
    for path in entries:
        if path.is_file() and _script_target(path.name) == host:
            from commonUtils.runtime.streams import file_sha256
            found.append(Launchable(step='', path=str(path), name=path.name, sha256=file_sha256(path),
                                    target=host, title=title, script=True))
    return found


def _launch_script(item, progress):
    script = Path(item.path)
    if not script.is_file():
        raise LaunchError(item.name + ' is no longer in the checkout.')
    progress('Starting ' + item.name + '…')
    if item.target == 'macos':
        # Terminal runs a .command file and keeps its output in view.
        result = subprocess.run(['/usr/bin/open', '-a', 'Terminal', str(script)], capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise LaunchError('Terminal could not run ' + item.name + ': ' + (result.stderr.strip()[-400:] or 'no reason given.'))
        return f'Started {item.name} in Terminal.'
    if item.target == 'windows':
        _detached(['cmd', '/c', 'start', '', str(script)], script.parent)
        return f'Started {item.name} in a console window.'
    for terminal, flag in _TERMINALS:
        found = shutil.which(terminal)
        if found:
            _detached([found, flag, 'bash', str(script)], script.parent)
            return f'Started {item.name} in {terminal}.'
    _detached(['bash', str(script)], script.parent)
    return f'Started {item.name}.'


_LAUNCHERS = {'macos': _launch_mac, 'ios-simulator': _launch_simulator, 'android-emulator': _launch_android,
              'linux': _launch_program, 'windows': _launch_program}


def launch(item, *, progress=None):
    """Open one Launchable here; returns what happened, or raises LaunchError."""
    if item.issue:
        raise LaunchError(item.issue)
    report = progress or (lambda text: None)
    try:
        return (_launch_script if item.script else _LAUNCHERS[item.target])(item, report)
    except LaunchError:
        raise
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or b'')
        detail = detail.decode(errors='replace') if isinstance(detail, bytes) else str(detail)
        raise LaunchError('Could not unpack ' + item.name + ': ' + (detail.strip()[-400:] or 'unknown error.')) from None
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise LaunchError(str(error) or type(error).__name__) from None


def run_launchables(run_directory, *, platform=None):
    """Launchables of a saved run folder (or its result.json)."""
    import json
    path = Path(run_directory)
    result = path if path.name == 'result.json' else path / 'result.json'
    try:
        report = json.loads(result.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise LaunchError('Cannot read the run report: ' + str(error)) from None
    if not isinstance(report, dict) or not isinstance(report.get('phases'), list):
        raise LaunchError('The run report has no steps.')
    return launchables(report['phases'], result.parent, platform=platform)


_runs = {}


def cached_run_launchables(result, *, platform=None):
    """run_launchables, reused while the report keeps its size and modification time."""
    path = Path(result)
    path = path if path.name == 'result.json' else path / 'result.json'
    try:
        stat = path.stat()
    except OSError:
        return []
    key = (str(path), stat.st_mtime_ns, stat.st_size, platform)
    if key not in _runs:
        try:
            value = run_launchables(path, platform=platform)
        except LaunchError:
            value = []
        if len(_runs) > 512:
            _runs.clear()
        _runs[key] = value
    return _runs[key]


def latest_builds(rows, *, limit=40, platform=None):
    """The newest build of each app and target across history rows (newest run first): [(Launchable, row)].

    Builds that cannot open on this host come last.
    """
    found = {}
    for row in rows[:limit]:
        if not isinstance(row, dict) or not row.get('path'):
            continue
        for item in cached_run_launchables(row['path'], platform=platform):
            found.setdefault((item.target, item.title), (item, row))
    return sorted(found.values(), key=lambda pair: not pair[0].available)


def describe(item, index):
    return dict(index=index, step=item.step, file=item.name, title=item.title, target=item.target,
                where=item.where, available=item.available, reason=item.issue, path=item.path)
