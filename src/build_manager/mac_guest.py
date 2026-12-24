# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The Manager's macOS build machine: an older Xcode in a dedicated Parallels macOS guest.

Current Xcode no longer builds or debugs for every system a project may still
target (Xcode 16 and later stop at iOS 15 for debugging, and newer releases
miscompile for the A7 and A8 chips that end at iOS 12), while that Xcode no
longer opens on the host's macOS. A dedicated macOS guest keeps the older Xcode:

    python -m build_manager.mac_guest setup [--xcode-xip XIP] [--ipsw IPSW --sha256 HEX]
    python -m build_manager.mac_guest connect [--user builder]
    python -m build_manager.mac_guest status | start | stop | console
    python -m build_manager.mac_guest install-xcode XIP
    python -m build_manager.mac_guest build-ios --source DIR --project PATH --scheme NAME --output ZIP [...]
    python -m build_manager.mac_guest build --source DIR --product PATH --output ZIP [--cache NAME] -- ARGS…

`setup` creates the guest, or recovers it from its recorded restore image, and
then does everything that needs no person, in order, each step only when it is
missing. It stops at the two steps that do: macOS Setup Assistant in the guest's
window, then `connect`, where the guest password is typed twice to authorize the
Manager's SSH key and passwordless sudo. Run `setup` again after each; it ends
with a ready guest. Like the Linux and Windows test machines (vm), the guest is
owned through its receipt `VM/macos.json`, which binds its Parallels UUID and
bundle and records what recreates it: the restore image and the Xcode archive,
both kept checksum-verified in `VM/media/`.

Builds there are always unsigned (CODE_SIGNING_ALLOWED=NO is added): signing
identities stay on the host. `build-ios` is what a project uses: it builds the
scheme for iOS devices in the guest, signs the result here with the project's
Apple signing settings (apple_resign), checks the bundle ID, minimum iOS,
architecture and signature, and can write those facts as JSON. Parallels
cannot pass USB devices to macOS guests on Apple Silicon, so devices are
reached from the host (legacy_ios, device_install).

`build` mirrors DIR into the guest under the cache NAME (`cache/NAME/source`),
runs xcodebuild there with the recorded Xcode (DEVELOPER_DIR) and brings PATH
back zipped; PATH is relative to the derived data `cache/NAME/derived` and may
end in a `*.app` pattern that matches one app. The source keeps one path per
cache because Xcode's derived data remembers it: a build from a new folder would
reuse a build description that points at the old one. Both stay, so later copies
and builds are incremental; builds of one cache take turns.

The guest's address comes from Parallels' DHCP leases for its MAC address, and
its SSH host key is pinned under a fixed alias, so a recreated or renumbered
guest needs no new configuration.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from uuid import UUID, uuid4

from .locking import workspace_lock
from .profiles import save_json
from .retention import linked
from .vm import VM

CHECKOUT = Path(__file__).resolve().parents[2]
GUEST_NAME = 'Build Deployment Manager (macOS 14)'
RECEIPT = 'macos.json'
KEY, KNOWN_HOSTS, HOST_ALIAS = 'macos-ssh', 'macos-known_hosts', 'build-manager-macos'
DEFAULT_USER = 'builder'
DEFAULT_XCODE = '/Applications/Xcode_15.4.app'
# The last macOS that runs Xcode 15.4, Apple's own restore image and its SHA-256.
IPSW_URL = ('https://updates.cdn-apple.com/2024SummerFCS/fullrestores/062-52859/'
            '932E0A8F-6644-4759-82DA-F8FA8DEA806A/UniversalMac_14.6.1_23G93_Restore.ipsw')
IPSW_SHA256 = 'e387251e63387150ba76cf784bdb97d2016e5d43c6f809c90a115eb067a097b8'
XCODE_DOWNLOADS = 'https://developer.apple.com/download/all/?q=Xcode%2015.4'
CPUS, MEMORY_MB = 8, 16384
FREE_SPACE = 100 * 1024**3  # restore image install, Xcode (about 40 GB expanded) and its iOS platform
WORKSPACES = 'build-manager'
LEASES = Path('/Library/Preferences/Parallels/parallels_dhcp_leases')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}')
USER = re.compile(r'[a-z_][a-z0-9_-]{0,31}')
PLATFORMS = ('iOS', 'tvOS', 'watchOS', 'visionOS')


def say(message):
    print(message, flush=True)


def sha256(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


# Ownership -------------------------------------------------------------------

class MacOSVM(VM):
    """This checkout's macOS build guest, created from a restore image and owned through VM/macos.json."""
    kind = 'macOS'
    memory = MEMORY_MB

    def __init__(self, checkout=None, client=None, event=lambda message: None):
        super().__init__(checkout or CHECKOUT, client, event)
        self.name = GUEST_NAME
        self.ownership_receipt_path = self.root / RECEIPT
        self.bundle = self.root / (self.name + '.macvm')

    def read_ownership_receipt(self):
        if linked(self.ownership_receipt_path):
            raise ValueError('VM ownership receipt cannot be a symlink.')
        if not self.ownership_receipt_path.exists():
            return None
        data = json.loads(self.ownership_receipt_path.read_text())
        if data.get('schema') != 1 or data.get('name') != self.name:
            raise ValueError('Invalid macOS build machine receipt ' + str(self.ownership_receipt_path) + '.')
        UUID(data['uuid'])
        if data.get('bundle') != str(self.bundle) or linked(self.bundle):
            raise ValueError('macOS build machine bundle ownership/path mismatch.')
        return data

    receipt = read_ownership_receipt

    def update(self, **values):
        with workspace_lock(self.root / '.provision.lock', timeout=60):
            record = self.read_ownership_receipt()
            record.update(values)
            save_json(self.ownership_receipt_path, record)
            return record

    def ensure(self, media=None, digest=None, *, restore=True):
        """Return the guest's status, registering its bundle or creating it from a verified restore image.

        A receipt's recorded image recreates a lost guest; otherwise MEDIA (with its SHA-256) or
        Apple's pinned macOS 14.6.1 image, downloaded into VM/media when absent, is used.
        A same-named guest without this receipt is never adopted.
        """
        if sys.platform != 'darwin':
            raise ValueError('The macOS build machine needs a Mac with Apple silicon and Parallels Desktop.')
        self.root.mkdir(mode=0o700, exist_ok=True)
        with workspace_lock(self.root / '.provision.lock', timeout=60):
            record, row = self.resolve_owned_guest()
            if row:
                return self.status()
            if record and self.bundle.exists():
                self.event('Registering the recorded macOS guest')
                self.run('register', self.bundle)
                return self.status()
            recipe = (record or {}).get('recipe') or {}
            media = Path(media or recipe.get('media') or self.root / 'media' / Path(IPSW_URL).name)
            digest = (digest or recipe.get('sha256') or IPSW_SHA256).lower()
            if not media.exists() and media.name == Path(IPSW_URL).name and digest == IPSW_SHA256:
                download(IPSW_URL, media)
            if sha256(media) != digest:
                raise ValueError('The restore image ' + str(media) + ' does not match its SHA-256.')
            if shutil.disk_usage(self.root).free < FREE_SPACE:
                raise ValueError('At least 100 GB of free space is needed to create the macOS build machine.')
            if record:
                save_json(self.ownership_receipt_path.with_suffix('.previous.json'), record)
            # A new guest has no account yet: only what reinstalls Xcode carries over.
            kept = {k: record[k] for k in ('xcode', 'xcode_media') if record and k in record}
            record = dict(schema=1, uuid=str(uuid4()), name=self.name, bundle=str(self.bundle), state='creating',
                          recipe=dict(kind='macos-ipsw', media=str(media), sha256=digest), **kept)
            save_json(self.ownership_receipt_path, record)
            say('Creating the macOS build machine from ' + media.name + ' (about 15 minutes)…')
            self.run('create', self.name, '-o', 'macos', '--restore-image', media, '--dst', self.root,
                     '--uuid', record['uuid'], timeout=7200)
            self.configure(record['uuid'])
            record['state'] = 'setup-assistant-required'
            save_json(self.ownership_receipt_path, record)
        return self.status()

    def configure(self, uid):
        """Fixed hardware for builds; the host profile and cloud stay unshared (macOS guests share no folders)."""
        self.run('set', uid, '--cpus', str(CPUS), '--memsize', str(MEMORY_MB))
        self.run('set', uid, '--shared-profile', 'off', '--shared-cloud', 'off')

    def mac_address(self):
        record, row = self.resolve_owned_guest()
        if not row:
            raise ValueError('Create the macOS build machine first: python -m build_manager.mac_guest setup')
        info = json.loads(self.run('list', '-i', record['uuid'], '--json'))
        info = info[0] if isinstance(info, list) else info
        return str(info.get('Hardware', {}).get('net0', {}).get('mac', '')).lower()

    def state(self):
        record, row = self.resolve_owned_guest()
        return row['status'] if row else 'missing'

    def requirements(self):
        return ('macOS 14 from Apple\'s restore image, a "builder" account with Remote Login, the Manager\'s SSH key '
                'and passwordless sudo (connect), then Xcode 15.4 with its iOS platform (install-xcode).')

    def probe(self, uid):
        return guest_facts(connection(self.checkout))

    def request_os_shutdown(self, record):
        """Shut macOS down over the Manager's SSH connection (its builder account has passwordless sudo).

        Parallels' stop request reaches the guest as a power-button press, which at the login
        window only wakes the display, so it is the fallback when SSH cannot reach the guest.
        """
        try:
            data = connection(self.checkout)
            result = ssh(data, 'sudo -n /sbin/shutdown -h now', check=False, timeout=60, quiet=True)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return False
        # 255 is ssh's own error; a connection the shutdown cut short still delivered it.
        return result.returncode == 0 or (result.returncode == 255 and 'closed' in (result.stderr or '').lower())


def guest(checkout=None):
    return MacOSVM(checkout)


def owned_receipt(checkout=None):
    record = guest(checkout).read_ownership_receipt()
    if not record:
        raise ValueError('There is no macOS build machine yet. Run: python -m build_manager.mac_guest setup')
    return record


# Network and SSH -----------------------------------------------------------------------------------------------------

def leased_address(mac, leases=LEASES):
    """The newest Parallels DHCP lease for MAC (hex digits, any case or separators), or ''."""
    wanted = re.sub(r'[^0-9a-f]', '', mac.lower())
    best = (0, '')
    try:
        lines = leases.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return ''
    for line in lines:
        match = re.fullmatch(r'\s*([0-9.]+)="(\d+),\d+,([0-9a-fA-F]+),[^"]*"\s*', line)
        if match and match.group(3).lower() == wanted:
            best = max(best, (int(match.group(2)), match.group(1)))
    return best[1]


def address(vm, record):
    """The guest's current address: its DHCP lease, else the last one that answered."""
    found = leased_address(vm.mac_address()) if vm.state() == 'running' else ''
    if found and found != record.get('host'):
        record = vm.update(host=found)
    if not record.get('host'):
        raise RuntimeError('Parallels reports no address for the macOS build machine yet; is it past its first boot?')
    return record['host']


def ssh_options(checkout=None, *, batch=True):
    directory = MacOSVM(checkout).root
    options = ['-i', str(directory / KEY), '-o', 'IdentitiesOnly=yes', '-o', 'HostKeyAlias=' + HOST_ALIAS,
               '-o', 'UserKnownHostsFile=' + str(directory / KNOWN_HOSTS), '-o', 'StrictHostKeyChecking=yes',
               '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=30']
    return options + (['-o', 'BatchMode=yes'] if batch else [])


def connection(checkout=None):
    """Who to reach and with which Xcode: user, host, xcode, uuid, checkout."""
    vm = guest(checkout)
    record = owned_receipt(checkout)
    if not record.get('user'):
        raise ValueError('The Manager cannot reach the macOS build machine yet. Run: '
                         'python -m build_manager.mac_guest connect')
    return dict(user=record['user'], host=address(vm, record), xcode=record.get('xcode') or DEFAULT_XCODE,
                uuid=record['uuid'], checkout=vm.checkout)


def target(data):
    return data['user'] + '@' + data['host']


def ssh(data, command, *, check=True, timeout=3600, quiet=False, capture=False):
    """Run one shell command line in the guest (login shell, so PATH is the user's)."""
    argv = ['ssh', *ssh_options(data['checkout']), target(data), command]
    result = subprocess.run(argv, timeout=timeout, text=True, capture_output=capture or quiet,
                            stdin=subprocess.DEVNULL)
    if check and result.returncode:
        detail = ((result.stderr or '') + (result.stdout or '')).strip().splitlines() if (capture or quiet) else []
        raise RuntimeError('Guest command failed (' + str(result.returncode) + ')' + (': ' + detail[-1] if detail else '.'))
    return result


def rsync(data, source, destination, *, timeout=3600):
    shell = 'ssh ' + ' '.join(shlex.quote(o) for o in ssh_options(data['checkout']))
    subprocess.run(['rsync', '-a', '--delete', '--exclude', '.DS_Store', '-e', shell, source, destination],
                   check=True, timeout=timeout)


def scp_from(data, remote, local, *, timeout=3600):
    subprocess.run(['scp', '-q', *ssh_options(data['checkout']), target(data) + ':' + remote, str(local)],
                   check=True, timeout=timeout)


def scp_to(data, local, remote, *, timeout=3600):
    subprocess.run(['scp', '-q', *ssh_options(data['checkout']), str(local), target(data) + ':' + remote],
                   check=True, timeout=timeout)


def reachable(data):
    return ssh(data, 'true', check=False, timeout=30, quiet=True).returncode == 0


def ensure_running(data=None, checkout=None, timeout=600):
    """Start or resume the owned guest if needed and wait until SSH answers; return a fresh connection."""
    vm = guest(checkout or (data or {}).get('checkout'))
    if vm.state() != 'running':
        say('Starting the macOS build machine…')
        vm.power('start')
    deadline = time.monotonic() + timeout
    while True:
        try:
            data = connection(vm.checkout)
            if reachable(data):
                return data
        except RuntimeError:
            pass  # no lease yet
        if time.monotonic() > deadline:
            raise RuntimeError('The macOS build machine did not answer over SSH.')
        time.sleep(5)


def port_open(host, port=22, timeout=3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# Setup ---------------------------------------------------------------------------------------------------------------

def download(url, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + '.partial')
    say('Downloading ' + path.name + ' from Apple (about 15 GB)…')
    subprocess.run(['curl', '--fail', '--location', '--continue-at', '-', '--output', str(partial), url],
                   check=True, timeout=6 * 3600)
    os.replace(partial, path)


def retain(path, folder):
    """A copy of PATH under FOLDER, cloned (no extra space on APFS), for recreating the guest later."""
    path, folder = Path(path).resolve(), Path(folder)
    if path.parent == folder.resolve():
        return path
    kept = folder / path.name
    if not kept.exists() or kept.stat().st_size != path.stat().st_size:
        folder.mkdir(parents=True, exist_ok=True)
        subprocess.run(['cp', '-c', str(path), str(kept)], check=True)
    return kept


def connect(user=DEFAULT_USER, checkout=None, *, wait=900):
    """Once per guest, interactive: pin its host key, authorize the Manager's key and passwordless sudo.

    The person types the guest password at two prompts. Passwordless sudo lets the Manager accept
    Xcode's license and finish its setup over SSH; the guest is a dedicated build machine.
    """
    if not USER.fullmatch(user):
        raise ValueError('Give the short name of the account created in the guest, e.g. builder.')
    vm = guest(checkout)
    record = owned_receipt(checkout)
    if vm.state() != 'running':
        vm.power('start')
    deadline = time.monotonic() + wait
    host = ''
    while not host or not port_open(host):
        if time.monotonic() > deadline:
            raise RuntimeError('The guest does not accept SSH. In its window, finish Setup Assistant and turn on '
                               'System Settings › General › Sharing › Remote Login, then run connect again.')
        host = leased_address(vm.mac_address()) or record.get('host', '')
        time.sleep(3)
    key = vm.root / KEY
    if not key.exists():
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'build-manager', '-f', str(key)], check=True)
    scan = subprocess.run(['ssh-keyscan', '-T', '10', '-t', 'ed25519', host], capture_output=True, text=True, timeout=30)
    lines = [line.split(None, 1)[1] for line in scan.stdout.splitlines() if line.strip() and not line.startswith('#')]
    if not lines:
        raise RuntimeError('Could not read the guest\'s SSH host key at ' + host + '.')
    (vm.root / KNOWN_HOSTS).write_text(''.join(HOST_ALIAS + ' ' + line + '\n' for line in lines), encoding='utf-8')
    data = dict(user=user, host=host, checkout=vm.checkout)
    if not reachable(data):
        say('Type the password of ' + user + ' in the guest (1 of 2): it authorizes the Manager\'s SSH key.')
        subprocess.run(['ssh-copy-id', '-i', str(key) + '.pub', *ssh_options(vm.checkout, batch=False)[2:],
                        target(data)], check=True, timeout=600)
    if ssh(data, 'sudo -n true', check=False, quiet=True, timeout=30).returncode:
        say('Type the same password once more (2 of 2): it lets the Manager run setup commands as administrator.')
        line = f"{user} ALL=(ALL) NOPASSWD: ALL"
        command = (f"echo {shlex.quote(line)} | sudo tee /etc/sudoers.d/{user} >/dev/null && "
                   f"sudo chmod 440 /etc/sudoers.d/{user} && sudo visudo -cq")
        subprocess.run(['ssh', '-t', *ssh_options(vm.checkout, batch=False), target(data), command],
                       check=True, timeout=600)
    if ssh(data, 'sudo -n true', check=False, quiet=True, timeout=30).returncode:
        raise RuntimeError('The guest still asks for a password for sudo.')
    vm.update(user=user, host=host, state='connected' if record.get('state') != 'ready' else 'ready')
    say('The Manager can reach the macOS build machine as ' + user + '.')
    return status(checkout)


def guest_facts(data):
    developer = shlex.quote(data['xcode'] + '/Contents/Developer')
    probe = ssh(data, 'sw_vers -productVersion; uname -m; DEVELOPER_DIR=' + developer + ' xcodebuild -version 2>&1 | head -2; '
                'DEVELOPER_DIR=' + developer + ' xcrun --sdk iphoneos --show-sdk-version 2>&1; '
                # Xcode 15+ builds for no iOS destination until its iOS platform (a runtime) is downloaded.
                'DEVELOPER_DIR=' + developer + ' xcrun simctl list runtimes 2>/dev/null | grep -m1 "^iOS "',
                check=False, timeout=120, capture=True)
    lines = probe.stdout.strip().splitlines()
    facts = dict(system='macOS', macos=lines[0] if lines else '', architecture=lines[1] if len(lines) > 1 else '')
    if len(lines) >= 5 and lines[2].startswith('Xcode '):
        facts.update(xcode=lines[2], xcode_build=lines[3].replace('Build version ', ''), ios_sdk=lines[4],
                     ios_platform=len(lines) >= 6)
    else:
        facts['problem'] = next((line for line in lines[2:] if line), 'Xcode is not installed at ' + data['xcode'] + '.')
    facts['ready'] = bool(facts.get('xcode') and re.fullmatch(r'\d+(\.\d+)+', facts.get('ios_sdk', ''))
                          and facts.get('ios_platform'))
    return facts


def status(checkout=None):
    """Ownership, power state and, when reachable, the guest's macOS, Xcode and iOS SDK."""
    vm = guest(checkout)
    record = vm.read_ownership_receipt()
    result = dict(vm.status(), xcode_path=(record or {}).get('xcode') or DEFAULT_XCODE)
    result.pop('note', None)
    if not record or result['state'] != 'running' or not record.get('user'):
        result['ready'] = False
        return result
    try:
        data = connection(checkout)
    except (RuntimeError, ValueError) as error:
        return dict(result, ready=False, problem=str(error))
    if not reachable(data):
        return dict(result, host=data['host'], ready=False, problem='The guest does not answer over SSH.')
    return dict(result, host=data['host'], user=data['user'], **guest_facts(data))


def install_xcode(xip, checkout=None, platform='iOS'):
    """Install an Apple-signed Xcode .xip in the guest, accept its license, finish its setup and add PLATFORM."""
    xip = Path(xip).expanduser().resolve()
    check = subprocess.run(['pkgutil', '--check-signature', str(xip)], capture_output=True, text=True)
    if check.returncode or 'signed Apple Software' not in check.stdout:
        raise ValueError(str(xip) + ' is not an Apple-signed Xcode archive.')
    vm = guest(checkout)
    kept = retain(xip, vm.root / 'media')
    data = ensure_running(checkout=checkout)
    target_app = data['xcode']
    staging = '~/' + WORKSPACES + '/xcode-' + uuid4().hex
    ssh(data, 'mkdir -p ' + staging)
    try:
        say('Copying ' + xip.name + ' to the guest…')
        scp_to(data, kept, staging + '/Xcode.xip')
        say('Expanding Xcode in the guest (about 10 minutes)…')
        name, folder = shlex.quote(Path(target_app).name), shlex.quote(str(Path(target_app).parent))
        ssh(data, f'set -e; cd {staging}; xip --expand Xcode.xip; rm Xcode.xip; app=$(ls -d *.app | head -1); '
                  f'sudo -n mkdir -p {folder}; sudo -n rm -rf {folder}/{name}; sudo -n mv "$app" {folder}/{name}',
            timeout=7200)
    finally:
        ssh(data, 'rm -rf ' + staging, check=False, quiet=True, timeout=300)
    vm.update(xcode=target_app, xcode_media=dict(media=str(kept), sha256=sha256(kept)))
    prepare_xcode(platform, checkout)


def prepare_xcode(platform='iOS', checkout=None):
    """Accept the recorded Xcode's license, finish its first launch and download PLATFORM (several GB).

    Xcode 15 and later build for no destination of a platform, devices included, until it is downloaded.
    """
    if platform not in PLATFORMS:
        raise ValueError('Choose one of ' + ', '.join(PLATFORMS) + '.')
    data = ensure_running(checkout=checkout)
    developer = shlex.quote(data['xcode'] + '/Contents/Developer')
    ssh(data, f'sudo -n env DEVELOPER_DIR={developer} xcodebuild -license accept', timeout=300)
    ssh(data, f'sudo -n env DEVELOPER_DIR={developer} xcodebuild -runFirstLaunch', timeout=1800)
    facts = guest_facts(data)
    if not facts.get('ios_platform') or platform != 'iOS':
        say('Downloading the ' + platform + ' platform for Xcode in the guest (about 7 GB)…')
        ssh(data, f'DEVELOPER_DIR={developer} xcodebuild -downloadPlatform {platform}', timeout=7200)


def setup(xcode_xip=None, ipsw=None, digest=None, checkout=None):
    """Create or recover the guest and finish every step that needs no person; say what is next."""
    vm = guest(checkout)
    vm.ensure(ipsw, digest)
    record = vm.read_ownership_receipt()
    if not record.get('user'):
        vm.power('start')
        vm.open_console()
        vm.update(state='setup-assistant-required')
        return dict(status(checkout), next_step=(
            'In the guest\'s window, finish Setup Assistant: skip the Apple Account, create the account "builder" '
            '(any password; you type it twice in the next step), then turn on System Settings › General › Sharing › '
            'Remote Login. Then run: python -m build_manager.mac_guest connect'))
    data = ensure_running(checkout=checkout)
    facts = guest_facts(data)
    if not facts.get('xcode'):
        xip = Path(xcode_xip) if xcode_xip else Path((record.get('xcode_media') or {}).get('media') or '/nonexistent')
        if not xip.is_file():
            return dict(status(checkout), next_step=(
                'Download Xcode 15.4 (Xcode_15.4.xip, signed in to your Apple Account) from ' + XCODE_DOWNLOADS
                + ', then run: python -m build_manager.mac_guest setup --xcode-xip ~/Downloads/Xcode_15.4.xip'))
        install_xcode(xip, checkout)
    elif not facts.get('ready'):
        prepare_xcode('iOS', checkout)
    result = status(checkout)
    if result.get('ready'):
        vm.update(state='ready')
        result['setup'] = 'ready'
    return result


# Building ------------------------------------------------------------------------------------------------------------

def build(source, product, output, arguments, *, cache='default', checkout=None):
    """Build unsigned in the guest and bring the zipped product back."""
    source, output = Path(source).resolve(), Path(output).resolve()
    if not source.is_dir():
        raise ValueError('The source folder ' + str(source) + ' does not exist.')
    if (not NAME.fullmatch(cache) or Path(product).is_absolute() or '..' in Path(product).parts
            or not re.fullmatch(r'[A-Za-z0-9 ._/-]+', str(Path(product).parent))
            or not re.fullmatch(r'[A-Za-z0-9._*-]+', Path(product).name)):
        raise ValueError('Use a simple cache name and a product path inside the derived data.')
    if any(a.startswith(('-derivedDataPath', 'DEVELOPMENT_TEAM', 'CODE_SIGN')) for a in arguments):
        raise ValueError('The build machine sets derived data and signing itself; leave them out.')
    vm = guest(checkout)
    with workspace_lock(vm.root / ('.build-' + cache + '.lock'), timeout=4 * 3600):
        data = ensure_running(checkout=checkout)
        workspace = WORKSPACES + '/' + uuid4().hex
        base = WORKSPACES + '/cache/' + cache
        derived = base + '/derived'
        ssh(data, f'mkdir -p {workspace} {base}/source {derived}', quiet=True)
        try:
            say('Copying the source to the macOS build machine…')
            rsync(data, str(source) + '/', target(data) + ':' + base + '/source/')
            developer = shlex.quote(data['xcode'] + '/Contents/Developer')
            command = ' '.join(shlex.quote(a) for a in ['xcodebuild', *arguments, '-derivedDataPath', '../derived',
                                                        'CODE_SIGNING_ALLOWED=NO', 'CODE_SIGNING_REQUIRED=NO'])
            say('+ ' + command)
            ssh(data, f'set -o pipefail; cd {base}/source && DEVELOPER_DIR={developer} {command}', timeout=7200)
            folder, pattern = str(Path(product).parent), Path(product).name
            found = ssh(data, f'cd {shlex.quote(derived + "/" + folder)} && ls -d {pattern}',
                        check=False, capture=True).stdout.split('\n')
            found = [name for name in found if name]
            if len(found) != 1:
                raise RuntimeError('Expected one ' + str(product) + ' in the derived data, found '
                                   + (', '.join(found) or 'none') + '.')
            built = shlex.quote(derived + '/' + folder + '/' + found[0])
            ssh(data, f'ditto -c -k --norsrc --noextattr --keepParent {built} {workspace}/product.zip')
            output.parent.mkdir(parents=True, exist_ok=True)
            output.unlink(missing_ok=True)
            scp_from(data, workspace + '/product.zip', output)
        finally:
            ssh(data, 'rm -rf ' + workspace, check=False, quiet=True, timeout=120)
    say('Built ' + found[0] + ' with ' + data['xcode'] + ' into ' + str(output) + '.')
    return output


def inspect_app(package):
    """Facts about the app in PACKAGE (a ZIP or .app): identity, minimum iOS, Xcode, SDK, architectures."""
    from .apple_resign import unpack
    with tempfile.TemporaryDirectory(prefix='build-manager-inspect-') as directory:
        app = unpack(package, Path(directory) / 'app')
        info = plistlib.loads((app / 'Info.plist').read_bytes())
        executable = app / info['CFBundleExecutable']
        architectures = subprocess.run(['lipo', '-archs', str(executable)], capture_output=True, text=True,
                                       check=True).stdout.split()
        subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True)
        return dict(app=app.name, bundle_id=info.get('CFBundleIdentifier'), version=info.get('CFBundleShortVersionString'),
                    build=info.get('CFBundleVersion'), minimum_ios=info.get('MinimumOSVersion'),
                    xcode=info.get('DTXcode'), xcode_build=info.get('DTXcodeBuild'), sdk=info.get('DTSDKName'),
                    architectures=architectures)


def build_ios(source, project, scheme, output, *, configuration='Release', cache=None, minimum_ios=None,
              bundle_id=None, architectures=('arm64',), arguments=(), info=None, devices=None, checkout=None):
    """Build SCHEME for iOS devices in the guest, sign it here, check it, and return its facts.

    PROJECT is the .xcodeproj or .xcworkspace, relative to SOURCE. The signing settings and the
    devices the profile must cover come from the command step's environment (apple_resign).
    """
    from .apple_resign import resign
    kind = '-workspace' if str(project).endswith('.xcworkspace') else '-project'
    if Path(project).is_absolute() or '..' in Path(project).parts or not (Path(source) / project).exists():
        raise ValueError(str(project) + ' is not a project inside ' + str(source) + '.')
    if not re.fullmatch(r'[A-Za-z0-9 ._-]+', configuration):
        raise ValueError('Give a simple build configuration name, e.g. Release.')
    if devices is None:
        devices = json.loads(os.environ.get('BUILD_MANAGER_IOS_DEVICES') or '[]')
    cache = cache or re.sub(r'[^A-Za-z0-9._-]', '-', scheme).strip('-') or 'default'
    with tempfile.TemporaryDirectory(prefix='build-manager-ios-') as directory:
        unsigned = Path(directory) / 'unsigned.zip'
        build(source, f'Build/Products/{configuration}-iphoneos/*.app', unsigned,
              [kind, str(project), '-scheme', scheme, '-configuration', configuration,
               '-destination', 'generic/platform=iOS', *arguments, 'build'], cache=cache, checkout=checkout)
        signed = resign(unsigned, output, devices=devices)
    facts = inspect_app(output)
    problems = []
    if bundle_id and facts['bundle_id'] != bundle_id:
        problems.append(f"the app is {facts['bundle_id']}, not {bundle_id}")
    if minimum_ios and facts['minimum_ios'] != minimum_ios:
        problems.append(f"it asks for iOS {facts['minimum_ios']}, not {minimum_ios}")
    if not set(architectures) <= set(facts['architectures']):
        problems.append('it is built for ' + ', '.join(facts['architectures']) + ', not ' + ', '.join(architectures))
    if problems:
        raise ValueError('The built app is not the one expected: ' + '; '.join(problems) + '.')
    facts.update(signing=dict(team=signed['team'], profile=signed['profile'], identity=signed['identity']),
                 devices=list(devices))
    if info:
        Path(info).parent.mkdir(parents=True, exist_ok=True)
        Path(info).write_text(json.dumps(facts, indent=2) + '\n', encoding='utf-8')
    say('Checked ' + facts['app'] + ': ' + str(facts['bundle_id']) + ', iOS ' + str(facts['minimum_ios']) + ' and later, '
        + ', '.join(facts['architectures']) + ', Xcode ' + str(facts['xcode']) + ', SDK ' + str(facts['sdk']) + '.')
    return facts


# Command line --------------------------------------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkout', type=Path, help='the Manager checkout that owns the guest (default: this one)')
    sub = parser.add_subparsers(dest='action', required=True)
    for name in ('status', 'start', 'stop', 'console'):
        sub.add_parser(name)
    make_setup = sub.add_parser('setup', help='create or recover the guest and finish what needs no person')
    make_setup.add_argument('--xcode-xip', type=Path, help='Xcode_15.4.xip from developer.apple.com')
    make_setup.add_argument('--ipsw', type=Path, help='another macOS restore image (default: Apple\'s macOS 14.6.1)')
    make_setup.add_argument('--sha256', help='the SHA-256 of --ipsw')
    join = sub.add_parser('connect', help='once per guest: authorize the Manager (asks for the guest password)')
    join.add_argument('--user', default=DEFAULT_USER)
    xcode = sub.add_parser('install-xcode')
    xcode.add_argument('xip', type=Path)
    prepare = sub.add_parser('prepare-xcode')
    prepare.add_argument('--platform', default='iOS', choices=PLATFORMS)
    ios = sub.add_parser('build-ios', help='build for iOS devices in the guest, sign here and check the app')
    ios.add_argument('--source', type=Path, required=True)
    ios.add_argument('--project', required=True, help='.xcodeproj or .xcworkspace, relative to --source')
    ios.add_argument('--scheme', required=True)
    ios.add_argument('--output', type=Path, required=True, help='the signed app, zipped')
    ios.add_argument('--configuration', default='Release')
    ios.add_argument('--cache', help='derived data name in the guest (default: the scheme)')
    ios.add_argument('--minimum-ios', help='fail unless the app asks for exactly this iOS (MinimumOSVersion)')
    ios.add_argument('--bundle-id', help='fail unless the app has this bundle ID')
    ios.add_argument('--info', type=Path, help='write the checked facts as JSON here')
    ios.add_argument('arguments', nargs=argparse.REMAINDER, help='-- then more xcodebuild arguments')
    make = sub.add_parser('build')
    make.add_argument('--source', type=Path, required=True)
    make.add_argument('--product', required=True)
    make.add_argument('--output', type=Path, required=True)
    make.add_argument('--cache', default='default')
    make.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    extra = lambda values: values[1:] if values[:1] == ['--'] else values
    vm = guest(args.checkout)
    from contextlib import nullcontext
    from .vm_reaper import in_use, started_by_hand
    # Work in the guest holds it against idle shutdown; a start from here is a person's.
    working = args.action not in ('status', 'start', 'stop', 'console')
    with in_use('macos', checkout=args.checkout) if working else nullcontext():
        return _main(args, vm, extra, started_by_hand)


def _main(args, vm, extra, started_by_hand):
    if args.action == 'status':
        result = status(args.checkout)
    elif args.action in ('start', 'stop'):
        result = vm.power(args.action)
        if args.action == 'start':
            started_by_hand('macos')
    elif args.action == 'console':
        result = vm.open_console()
    elif args.action == 'setup':
        result = setup(args.xcode_xip, args.ipsw, args.sha256, args.checkout)
    elif args.action == 'connect':
        result = connect(args.user, args.checkout)
    elif args.action == 'install-xcode':
        install_xcode(args.xip, args.checkout)
        result = status(args.checkout)
    elif args.action == 'prepare-xcode':
        prepare_xcode(args.platform, args.checkout)
        result = status(args.checkout)
    elif args.action == 'build-ios':
        result = build_ios(args.source, args.project, args.scheme, args.output, configuration=args.configuration,
                           cache=args.cache, minimum_ios=args.minimum_ios, bundle_id=args.bundle_id,
                           arguments=extra(args.arguments), info=args.info, checkout=args.checkout)
    else:
        build(args.source, args.product, args.output, extra(args.arguments), cache=args.cache, checkout=args.checkout)
        return 0
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
