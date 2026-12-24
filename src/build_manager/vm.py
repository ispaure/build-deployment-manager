# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Dedicated, ownership-checked Parallels test machines. No Qt or project imports."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from .retention import linked
import platform
import re
import shutil
import subprocess
import sys
import time
from uuid import UUID, uuid4

from .locking import workspace_lock
from .parallels import Parallels, ParallelsStartTimeout
from .profiles import save_json
from .redaction import Redactor


VM_HOME_ENVIRONMENT = 'BUILD_MANAGER_VM_HOME'


def vm_home():
    """The Manager checkout whose VM/ folder holds the dedicated guests' ownership receipts.

    Project tooling imports a pinned copy of this package from its own folder,
    which has no VM/. The running Manager names its checkout in
    BUILD_MANAGER_VM_HOME for every step; without it, this package's checkout.
    """
    configured = os.environ.get(VM_HOME_ENVIRONMENT, '').strip()
    return Path(configured).resolve() if configured else Path(__file__).resolve().parents[2]


def dedicated_guest(kind, checkout=None):
    """Read the owned registration without starting or probing the guest OS."""
    classes = {'linux': LinuxVM, 'windows': WindowsVM}
    if kind not in classes:
        raise ValueError('Choose linux or windows for a dedicated test machine.')
    checkout = checkout or vm_home()
    vm = classes[kind](checkout)
    if not vm.read_ownership_receipt():
        return ''
    record, row = vm.resolve_owned_guest()
    return record['uuid'] if record and row else ''


# Parallels can cancel a start or resume that later succeeds, for example while the host is
# short of memory, so a canceled power request is asked again after these pauses (seconds).
RETRY_PAUSES = (15, 45, 90)
CANCELED = re.compile(r'operation (has been )?cancell?ed', re.I)
RESTORE_FAILED = re.compile(r'Restore failed\. Reason :.*?(The virtual machine failed to restore[^"}\n]*?)\.?["}\n]')
RESTORE_QUESTION = re.compile(r'PET_QUESTION_\w*RESTORE\w*')


class ParallelsRestoreFailed(RuntimeError):
    """Parallels cannot restore a guest's suspended state; only discarding that state starts it."""


def restore_failure(log, offset):
    """The reason the guest's parallels.log gives, after ``offset``, for not restoring its saved state."""
    try:
        with open(log, 'rb') as handle:
            if handle.seek(0, os.SEEK_END) >= offset:
                handle.seek(offset)
            else:
                handle.seek(0)  # The log was rotated during the attempt.
            text = handle.read().decode('utf-8', 'replace')
    except OSError:
        return ''
    found = RESTORE_FAILED.search(text)
    if found:
        return found.group(1).strip()
    return 'Parallels asked whether to discard the suspended state' if RESTORE_QUESTION.search(text) else ''


def log_size(log):
    try:
        return os.path.getsize(log)
    except OSError:
        return 0


def resume_dedicated_guest(selected, *, client, checkout=None):
    """Resume only the Manager checkout's recorded test guest; never adopt a held VM."""
    checkout = checkout or vm_home()
    for cls in (LinuxVM, WindowsVM):
        vm = cls(checkout, client)
        record = vm.read_ownership_receipt()
        if record and record['uuid'] == selected['uuid'].strip('{}'):
            # power rechecks the UUID, bundle path and current state under its lock.
            vm.power('start')
            return
    raise ValueError('Suspended guest is not an owned dedicated test machine; resume it explicitly in Parallels.')


class VM:
    """Reuse our recorded guest, register its relocated bundle, or create it missing.

    A same-named machine without this checkout's receipt is never adopted. OS
    installation and test readiness are separate from creating virtual hardware.
    """
    kind = distribution = ''
    memory = 4096

    def __init__(self, checkout, client=None, event=lambda message: None):
        self.checkout = Path(checkout).resolve()
        self.root = self.checkout / 'VM'
        if linked(self.root):
            raise ValueError('VM storage must be a real directory inside this checkout.')
        self.client = client or Parallels()
        self.event = event
        self.name = f'Build Deployment Manager ({self.kind})'
        self.ownership_receipt_path = self.root / (self.kind.lower() + '.json')

    def run(self, *args, timeout=120):
        """Run a prlctl command and return stdout; a failed exit raises a redacted RuntimeError."""
        self.event(' '.join(args[:2]))
        result = subprocess.run([self.client.executable, *map(str, args)],
                                capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError(Redactor()((result.stderr or result.stdout)[-4000:]))
        return result.stdout

    def read_ownership_receipt(self):
        """Return this checkout's validated ownership receipt, or None when none is recorded.

        Raise ValueError for a linked receipt or bundle, a schema, name or UUID mismatch, or a
        bundle path other than this checkout's VM/<name>.pvm.
        """
        if linked(self.ownership_receipt_path):
            raise ValueError('VM ownership receipt cannot be a symlink.')
        if not self.ownership_receipt_path.exists():
            return None
        data = json.loads(self.ownership_receipt_path.read_text())
        if data.get('schema') != 1 or data.get('name') != self.name:
            raise ValueError('Invalid VM ownership receipt.')
        UUID(data['uuid'])
        expected = self.root / (self.name + '.pvm')
        if data.get('bundle') != str(expected) or linked(expected):
            raise ValueError('VM bundle ownership/path mismatch.')
        return data

    def resolve_owned_guest(self):
        """Return (receipt, inventory row) for the owned guest; row is None when it is unregistered.

        Fail closed with ValueError when a same-named or same-UUID guest conflicts with the
        receipt, or when Parallels reports the recorded guest's home outside its recorded bundle.
        """
        record = self.read_ownership_receipt()
        rows = self.client.inventory()
        matches = [r for r in rows if r['name'] == self.name or
                   (record and r['uuid'].strip('{}') == record['uuid'])]
        if not matches:
            return record, None
        if not record or len(matches) != 1 or matches[0]['uuid'].strip('{}') != record['uuid']:
            raise ValueError('A conflicting VM exists. Only this checkout’s recorded UUID may be used.')
        # Inventory alone cannot establish that a guest still lives in our folder.
        info = json.loads(self.run('list', record['uuid'], '--info', '--json'))
        if isinstance(info, list):
            info = info[0]
        home = info.get('Home') or info.get('home')
        if not home or Path(home).resolve() != Path(record['bundle']).resolve():
            raise ValueError('Recorded guest moved outside this checkout’s VM folder.')
        return record, matches[0]

    # Compatibility for project adapters using the earlier VM accessors.
    receipt = read_ownership_receipt
    selected = resolve_owned_guest

    @property
    def record(self):
        """Path of the ownership receipt JSON file in this checkout's VM folder."""
        return self.ownership_receipt_path

    def ensure(self, *, restore=True):
        """Create, register or recover the owned guest's hardware on macOS and return its status.

        With restore, a receipt carrying a restore recipe reinstalls the OS from its retained media
        through the matching initializer, which re-verifies the checksum, and the recipe is then
        dropped. A recipe for another OS raises ValueError. A same-named guest is never adopted.
        """
        result = self._ensure_hardware()
        record = self.read_ownership_receipt()
        recipe = record.get('restore_recipe') if record else None
        if restore and recipe:
            methods = {'fedora-cloud': getattr(self, 'initialize_cloud', None),
                       'windows': getattr(self, 'initialize_unattended', None)}
            method = methods.get(recipe.get('kind'))
            if not method:
                raise ValueError('Saved recreation recipe does not match this guest OS.')
            self.event('Recreating OS from verified retained installation media')
            result = method(recipe['media'], recipe['sha256'])
            with workspace_lock(self.root / '.provision.lock'):
                record = self.read_ownership_receipt()
                record.pop('restore_recipe', None)
                save_json(self.ownership_receipt_path, record)
        return result

    def _ensure_hardware(self):
        if platform.system() != 'Darwin':
            raise ValueError('Dedicated Parallels provisioning requires macOS.')
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.root.chmod(0o700)
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if row:
                if record.get('state') == 'creating':
                    if row['status'] != 'stopped':
                        raise ValueError('Stop the partially configured guest before recovering setup.')
                    self.configure(record['uuid'])
                    record['state'] = 'installation-required'
                    save_json(self.ownership_receipt_path, record)
                return self.status()
            if record and Path(record['bundle']).exists():
                self.run('register', record['bundle'])
                return self.status()
            if shutil.disk_usage(self.root).free < 24 * 1024**3:
                raise ValueError('At least 24 GiB of host free space is required before creating a guest.')
            if record:
                # Keep prior identities for audit, never overwrite a surviving bundle.
                save_json(self.ownership_receipt_path.with_suffix('.previous.json'), record)
            recipe = record.get('recipe') if record else None
            record = dict(schema=1, uuid=str(uuid4()), name=self.name,
                          bundle=str(self.root / (self.name + '.pvm')), state='creating')
            if recipe: record['restore_recipe'] = recipe
            save_json(self.ownership_receipt_path, record)
            self.run('create', self.name, '--distribution', self.distribution,
                     '--dst', self.root, '--uuid', record['uuid'])
            self.configure(record['uuid'])
            record['state'] = 'installation-required'
            save_json(self.ownership_receipt_path, record)
            return self.status()

    def configure(self, uid):
        """Apply fixed guest hardware and isolation: 4 CPUs, the class memory size, isolated VM.

        Shared folders, profile, clipboard and cloud are all turned off.
        """
        self.run('set', uid, '--cpus', '4', '--memsize', str(self.memory))
        self.run('set', uid, '--isolate-vm', 'on')
        self.run('set', uid, '--shf-host', 'off', '--shf-guest', 'off')
        self.run('set', uid, '--shared-profile', 'off', '--shared-clipboard', 'off', '--shared-cloud', 'off')

    def initialize(self, media, sha256):
        """Attach verified installer media. Subclasses define OS prerequisites."""
        path = Path(media).resolve(strict=True)
        if not path.is_file() or path.suffix.lower() != '.iso':
            raise ValueError('Select an OS installer ISO file.')
        if len(sha256) != 64 or any(c not in '0123456789abcdefABCDEF' for c in sha256):
            raise ValueError('Supply the vendor’s SHA-256 for the installer ISO.')
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest.lower() != sha256.lower():
            raise ValueError('Installer checksum mismatch.')
        self.ensure(restore=False)
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if row['status'] != 'stopped':
                raise ValueError('Stop this dedicated VM before attaching installation media.')
            self.run('set', record['uuid'], '--device-set', 'cdrom0', '--image', path, '--connect')
            record.update(media=str(path), media_sha256=digest, state='installation-required')
            save_json(self.ownership_receipt_path, record)
        return self.status()

    def power(self, action):
        """Start, resume or ACPI-stop the owned guest under the provisioning lock.

        A guest already in the requested state is left alone. Other states the action cannot handle
        raise ValueError, and an unacknowledged start raises ParallelsStartTimeout. Starting records
        ever_started in the receipt. Return the guest's status.
        """
        if action not in ('start', 'stop'):
            raise ValueError('Unsupported VM power action.')
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if not row:
                raise ValueError('Create or recover this dedicated VM first.')
            if (action == 'start' and row['status'] == 'running') or (action == 'stop' and row['status'] == 'stopped'):
                return self.status()
            allowed = ('stopped', 'running', 'suspended') if action == 'start' else ('stopped', 'running')
            if row['status'] not in allowed:
                raise ValueError('VM is busy; inspect it in Parallels before continuing.')
            if action == 'start':
                record['ever_started'] = True
                save_json(self.ownership_receipt_path, record)
            if action == 'stop':
                self.shut_down(record)
            else:
                self.start_owned(record, row)
        return self.status()

    # The guest's own OS shuts it down; Parallels' ACPI request is the fallback. prlctl's
    # ACPI stop gives up after 120 s and then powers a Linux guest off by force, and a
    # macOS guest at its login window only wakes its display for it, so neither is relied on.
    SHUTDOWN = ()  # the guest command that powers the OS off, run through prlctl exec
    STOP_WAIT = 300  # seconds a shutdown may take before the stop reports it still running
    STOP_POLL = 5

    def request_os_shutdown(self, record):
        """Ask the guest OS to power off from inside; True when the request was delivered."""
        if not self.SHUTDOWN or record.get('guest_command_control') != 'explicitly-approved':
            return False
        try:
            # The command often ends with the connection as the guest goes down: its exit says nothing.
            subprocess.run(self.client.command(record['uuid'], list(self.SHUTDOWN)), capture_output=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            pass
        except (OSError, ValueError):
            return False
        return True

    def shut_down(self, record, *, clock=time.monotonic, sleep=time.sleep):
        """Shut the guest down cleanly and wait until Parallels reports it stopped; never force it."""
        how = 'its own OS'
        if not self.request_os_shutdown(record):
            how = 'an ACPI request'
            # ACPI shutdown remains usable before guest tools are installed.
            try:
                self.run('stop', record['uuid'], '--acpi', timeout=self.STOP_WAIT)
            except subprocess.TimeoutExpired:
                pass
            except RuntimeError as error:
                if self.power_state(record) != 'stopped':
                    raise RuntimeError(f'{self.name} did not shut down after {how}: {error}') from error
        deadline = clock() + self.STOP_WAIT
        while (state := self.power_state(record)) != 'stopped':
            if clock() >= deadline:
                raise RuntimeError(f'{self.name} is still {state} {self.STOP_WAIT // 60} minutes after {how} asked '
                                   'it to shut down. Nothing was forced. Open its console to see what holds it, '
                                   'then shut it down from inside the guest.')
            sleep(self.STOP_POLL)

    def power_state(self, record):
        """The owned guest's Parallels power state, or 'missing'."""
        row = next((item for item in self.client.inventory()
                    if item['uuid'].strip('{}') == record['uuid'].strip('{}')), None)
        return row['status'] if row else 'missing'

    def start_owned(self, record, row):
        """Start or resume the owned guest, asking again when Parallels cancels the request.

        A cancel that the guest's log explains as an unrestorable suspended state raises
        ParallelsRestoreFailed at once, with the way out; retrying cannot fix it.
        """
        log = Path(record['bundle']) / 'parallels.log'
        current = row
        for pause in (0, *RETRY_PAUSES):
            if pause:
                self.event(f'Parallels canceled the request; asking again in {pause} s')
                time.sleep(pause)
                current = next((r for r in self.client.inventory()
                                if r['uuid'].strip('{}') == record['uuid']), None)
                if current is None:
                    raise ValueError('The VM is no longer registered; inspect it in Parallels before continuing.')
                if current['status'] == 'running':
                    return
                if current['status'] not in ('stopped', 'suspended'):
                    raise ValueError('VM is busy; inspect it in Parallels before continuing.')
            verb = 'resume' if current['status'] == 'suspended' else 'start'
            offset = log_size(log)
            try:
                self.run(verb, record['uuid'])
                return
            except subprocess.TimeoutExpired as error:
                raise ParallelsStartTimeout(current, error) from error
            except RuntimeError as error:
                if not CANCELED.search(str(error)):
                    raise
                reason = restore_failure(log, offset)
                if reason:
                    raise ParallelsRestoreFailed(
                        f'{self.name} cannot {verb}: Parallels cannot restore its suspended state ({reason}). '
                        'Retrying will not help. Discarding that state loses what was in the guest\'s memory '
                        f"and keeps its disk: run prlctl stop {record['uuid']} --drop-state, or start it in "
                        'Parallels Desktop and choose to discard, then run or resume the work again.') from error
                last = error
        raise RuntimeError(f'Parallels canceled every request to {verb} {self.name} ({last}). Look in Parallels '
                           'Desktop for a waiting dialog, such as a licence, resource or moved-VM question, '
                           f"and in {log} for the reason.") from last

    def status(self):
        """Return the owned guest's identity, storage, power state, setup stage and requirements."""
        record, row = self.resolve_owned_guest()
        return dict(name=self.name, kind=self.kind, uuid=record['uuid'] if record else None,
                    storage=str(self.root), state=row['status'] if row else 'missing',
                    setup=record.get('state', 'installation-required') if record else 'not-created',
                    requirements=self.requirements(), note='Run Check readiness after OS and guest tools installation.')

    def enable_guest_commands(self, *, approved=False):
        """Explicit operator action; never part of automatic guest initialization."""
        if approved is not True:
            raise ValueError('Explicit approval is required to release blanket VM isolation for guest commands.')
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if not row:
                raise ValueError('Create or recover this owned guest first.')
            self.run('set', record['uuid'], '--shf-host', 'off', '--shf-guest', 'off')
            self.run('set', record['uuid'], '--shared-profile', 'off', '--shared-clipboard', 'off', '--shared-cloud', 'off')
            self.run('set', record['uuid'], '--isolate-vm', 'off')
            record['guest_command_control'] = 'explicitly-approved'
            save_json(self.ownership_receipt_path, record)
        return self.status()

    def open_console(self):
        """Open the registered owned guest's bundle in Parallels Desktop and return its status."""
        record, row = self.resolve_owned_guest()
        if not row:
            raise ValueError('Create or recover this dedicated guest before opening its console.')
        subprocess.run(['open', '-a', 'Parallels Desktop', record['bundle']], check=True, timeout=30)
        return self.status()

    def readiness(self):
        """Verify the running owned guest reports its OS, Python 3.12+ and Git, then mark it ready.

        The probe proof, with Android host capabilities for the guest added, is saved to
        <kind>-readiness.json and returned with the status; the receipt becomes test-tools-ready.
        A guest that is not running, or any failed check, raises ValueError.
        """
        record, row = self.resolve_owned_guest()
        if not row or row['status'] != 'running':
            raise ValueError('Start the installed dedicated guest before checking readiness.')
        proof = self.probe(record['uuid'])
        if (not isinstance(proof, dict) or proof.get('system') != self.kind or
                tuple(proof.get('python_version', ())) < (3, 12) or not proof.get('git')):
            raise ValueError('Guest OS/Python/Git readiness is incomplete: ' + json.dumps(proof))
        from .hosts import capabilities
        proof['capabilities'] = capabilities(('android',), system=proof['system'],
                                             architecture=proof.get('architecture', 'unknown'))
        save_json(self.root / (self.kind.lower() + '-readiness.json'), proof)
        record['state'] = 'test-tools-ready'
        save_json(self.ownership_receipt_path, record)
        return dict(self.status(), readiness=proof)

    def requirements(self):
        """Describe the OS and tools the operator must install; defined by subclasses."""
        raise NotImplementedError

    def probe(self, uid):
        """Return the guest's system, architecture, Python and Git facts; defined by subclasses."""
        raise NotImplementedError


class LinuxVM(VM):
    """This checkout's dedicated Fedora ARM64 test guest, owned through its VM folder receipt."""
    kind, distribution = 'Linux', 'fedora-core'
    # Its desktop session takes the power-button request for itself, so ACPI alone never ends.
    SHUTDOWN = ('systemctl', 'poweroff')

    def initialize(self, media, sha256):
        """Attach a checksum-verified installer ISO to the stopped owned guest, as the base does."""
        return super().initialize(media, sha256)

    def initialize_cloud(self, media, sha256):
        """Install a verified Fedora cloud disk and a private NoCloud seed.

        Only a newly created, never-started guest may receive the initial disk.
        Repeating this operation reuses the disk; it never overwrites guest data.
        """
        from .vm_bootstrap import fedora_seed, import_fedora_disk
        path = Path(media).resolve(strict=True)
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if len(sha256) != 64 or digest != sha256.lower():
            raise ValueError('Fedora cloud image checksum mismatch.')
        self.ensure(restore=False)
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if record.get('cloud_initialized'):
                return self.status()
            if row['status'] != 'stopped' or record.get('ever_started') or record.get('state') != 'installation-required':
                raise ValueError('Cloud initialization requires a new stopped dedicated guest.')
            disk = Path(record['bundle']) / 'Fedora.hdd'
            if disk.exists():
                raise ValueError('A Fedora disk already exists; recover it explicitly instead of overwriting it.')
            import_fedora_disk(path, disk, self.event)
            seed = fedora_seed(self.root, record['uuid'])
            self.run('set', record['uuid'], '--device-del', 'hdd0')
            self.run('set', record['uuid'], '--device-add', 'hdd', '--image', disk, '--iface', 'nvme')
            self.run('set', record['uuid'], '--device-set', 'cdrom0', '--image', seed, '--connect')
            tools = Path('/Applications/Parallels Desktop.app/Contents/Resources/Tools/prl-tools-lin-arm.iso')
            self.run('set', record['uuid'], '--device-add', 'cdrom', '--image', tools)
            self.run('set', record['uuid'], '--device-set', 'cdrom1', '--connect')
            record.update(cloud_initialized=True, media=str(path), media_sha256=digest, state='first-boot-required',
                          recipe=dict(kind='fedora-cloud', media=str(path), sha256=digest))
            save_json(self.ownership_receipt_path, record)
        return self.status()

    def requirements(self):
        """Describe the Fedora guest prerequisites; Android acceleration is checked separately."""
        return 'Fedora ARM64, Parallels Tools, Python ≥3.12, Git, venv/pip and a desktop session. Android needs a separate acceleration check.'

    def probe(self, uid):
        """Run python3 in the guest and return its system, architecture, Python and Git facts.

        The result also reports whether /dev/kvm is readable and writable.
        """
        code = "import json,platform,shutil,sys;print(json.dumps(dict(system=platform.system(),architecture=platform.machine(),python=sys.version,python_version=list(sys.version_info[:3]),git=shutil.which('git'),kvm=__import__('os').access('/dev/kvm',6))))"
        return json.loads(self.client.execute(uid, ['python3', '-c', code]))


class WindowsVM(VM):
    """This checkout's dedicated Windows 11 ARM64 test guest, owned through its VM receipt."""
    kind, distribution, memory = 'Windows', 'win-11', 6144
    SHUTDOWN = ('shutdown.exe', '/s', '/t', '0')

    def ensure_test_session(self, selector):
        """Get an interactive session on this checkout's unattended Windows guest."""
        from . import windows_signin
        uid = str(UUID(selector.strip('{}')))
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if (not record or not record.get('windows_initialized') or not row
                    or record['uuid'] != uid or row['status'] != 'running'):
                raise ValueError('Automatic sign-in requires the running Manager-owned Windows test guest.')
            state = windows_signin.wait_for_session(self.client, uid, 40, accept_empty=True)
            if state == 'present':
                return
            if state != 'empty':
                raise RuntimeError('Windows guest tools did not report an interactive session state.')
            windows_signin.configure(self.client, uid, windows_signin.read_login(self.root))
            # A cold boot may have signed in while servicing the configuration request.
            if windows_signin.session_state(self.client, uid) == 'empty':
                self.run('exec', uid, 'shutdown.exe', '/r', '/t', '0', timeout=20)
            if windows_signin.wait_for_session(self.client, uid, 120) != 'present':
                raise RuntimeError('The dedicated Windows guest did not complete automatic sign-in.')

    def power(self, action):
        """Power the owned guest as the base does and return its status.

        After starting a test-tools-ready guest set up unattended, also ensure its interactive
        test session.
        """
        result = super().power(action)
        if action == 'start' and result['setup'] == 'test-tools-ready':
            record = self.read_ownership_receipt()
            if record and record.get('windows_initialized'):
                self.ensure_test_session(record['uuid'])
        return result

    def symlink_policy(self):
        """Return whether Developer Mode is approved in windows-policy.json, outside the bundle.

        A missing policy means False; a linked or malformed policy raises ValueError.
        """
        path = self.root / 'windows-policy.json'
        if linked(path):
            raise ValueError('Windows policy cannot be a symlink.')
        if not path.exists():
            return False
        data = json.loads(path.read_text())
        if data != dict(schema=1, developer_mode_approved=True):
            raise ValueError('Invalid Windows initialization policy.')
        return True

    def enable_symlink_testing(self, *, approved=False):
        """Record explicit role approval outside the disposable guest bundle."""
        if not approved:
            raise ValueError('Explicit approval is required for Windows Developer Mode.')
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if not record or not row or row['status'] != 'running':
                raise ValueError('Start the recorded Windows guest before enabling symlink testing.')
            self.symlink_policy()  # Reject linked or malformed policy before any mutation.
            save_json(self.root / 'windows-policy.json', dict(schema=1, developer_mode_approved=True))
            self.run('exec', record['uuid'], 'reg.exe', 'add',
                     r'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock',
                     '/v', 'AllowDevelopmentWithoutDevLicense', '/t', 'REG_DWORD', '/d', '1', '/f')
        return dict(self.status(), developer_mode=True, recreation_policy_saved=True)

    def initialize(self, media, sha256):
        """Attach a checksum-verified installer ISO to the stopped owned guest, as the base does."""
        return super().initialize(media, sha256)

    def initialize_unattended(self, media, sha256):
        """Attach verified Windows media and an unattended-setup seed to a new owned guest.

        Only a stopped, never-started guest qualifies, rechecked after the media is attached;
        an initialized guest returns its status unchanged. The seed enables Developer Mode only
        under the saved policy, the installer boots first, and the receipt records the recreation
        recipe.
        """
        from .vm_bootstrap import windows_seed
        self.ensure(restore=False)
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if record.get('windows_initialized'):
                return self.status()
            if row['status'] != 'stopped' or record.get('ever_started'):
                raise ValueError('Unattended disk installation is only allowed on a new, never-started guest.')
        self.initialize(media, sha256)
        with workspace_lock(self.root / '.provision.lock'):
            record, row = self.resolve_owned_guest()
            if row['status'] != 'stopped' or record.get('ever_started'):
                raise ValueError('Guest changed while preparing setup; installation stopped.')
            seed = windows_seed(self.root, developer_mode=self.symlink_policy())
            self.run('set', record['uuid'], '--device-add', 'cdrom', '--image', seed)
            self.run('set', record['uuid'], '--device-set', 'cdrom1', '--connect')
            self.run('set', record['uuid'], '--device-bootorder', 'cdrom0 hdd0')
            record.update(windows_initialized=True, state='first-boot-required',
                          recipe=dict(kind='windows', media=record['media'], sha256=record['media_sha256']))
            save_json(self.ownership_receipt_path, record)
        return self.status()

    def requirements(self):
        """Describe the Windows guest prerequisites; nested Android acceleration is separate."""
        return 'Windows 11 ARM64, completed Windows setup/license, Parallels Tools, Python ≥3.12, Git and an interactive test user. Nested Android acceleration is a separate gate.'

    def probe(self, uid):
        """Return the guest's system, architecture, Python and Git as reported through PowerShell.

        A guest set up unattended first has its interactive test session ensured.
        """
        record = self.read_ownership_receipt()
        if record and record.get('windows_initialized'):
            self.ensure_test_session(uid)
        script = "$ErrorActionPreference='Stop';$env:Path=[Environment]::GetEnvironmentVariable('Path','Machine')+';'+[Environment]::GetEnvironmentVariable('Path','User');$v=& python -c 'import json,platform,sys;print(json.dumps(dict(system=platform.system(),architecture=platform.machine(),python=sys.version,python_version=list(sys.version_info[:3]))))';if($LASTEXITCODE -ne 0){throw 'Python unavailable'};$r=$v|ConvertFrom-Json;$r|Add-Member -NotePropertyName git -NotePropertyValue (Get-Command git -ErrorAction Stop).Source;$r|ConvertTo-Json -Compress"
        return json.loads(self.client.powershell(uid, script))


def main(argv=None):
    """Run one dedicated-VM action from the command line and print its JSON result.

    Return 0 on success; errors are printed redacted to stderr and return 1.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('linux', 'windows'))
    parser.add_argument('action', choices=('status', 'ensure', 'initialize', 'initialize-cloud', 'initialize-windows', 'start', 'stop', 'readiness', 'enable-guest-commands', 'enable-symlink-testing', 'open-console', 'ensure-test-session'))
    parser.add_argument('--checkout', type=Path, required=True)
    parser.add_argument('--media', type=Path)
    parser.add_argument('--sha256', default='')
    parser.add_argument('--approve-guest-commands', action='store_true', help='Explicitly release blanket VM isolation for the selected owned guest; host sharing stays off')
    parser.add_argument('--approve-developer-mode', action='store_true', help='Approve Windows symlink capability for this owned guest and future recreations')
    args = parser.parse_args(argv)
    try:
        vm = (LinuxVM if args.kind == 'linux' else WindowsVM)(args.checkout)
        if args.action in ('initialize', 'initialize-cloud', 'initialize-windows'):
            if not args.media:
                raise ValueError('Select installer media and its vendor checksum.')
            if args.action == 'initialize-cloud' and not isinstance(vm, LinuxVM) or args.action == 'initialize-windows' and not isinstance(vm, WindowsVM):
                raise ValueError('Initialization method does not match the selected OS.')
            method = {'initialize': vm.initialize, 'initialize-cloud': getattr(vm, 'initialize_cloud', None),
                      'initialize-windows':getattr(vm, 'initialize_unattended', None)}[args.action]
            result = method(args.media, args.sha256)
        elif args.action == 'enable-guest-commands':
            result = vm.enable_guest_commands(approved=args.approve_guest_commands)
        elif args.action == 'enable-symlink-testing':
            if not isinstance(vm, WindowsVM):
                raise ValueError('Symlink policy applies only to Windows.')
            result = vm.enable_symlink_testing(approved=args.approve_developer_mode)
        elif args.action == 'ensure-test-session':
            if not isinstance(vm, WindowsVM):
                raise ValueError('Automatic sign-in applies only to the dedicated Windows guest.')
            record = vm.read_ownership_receipt()
            if not record:
                raise ValueError('Create or recover this dedicated Windows guest first.')
            vm.ensure_test_session(record['uuid'])
            result = dict(status='interactive-test-session-ready')
        elif args.action == 'open-console':
            result = vm.open_console()
        elif args.action in ('start', 'stop'):
            result = vm.power(args.action)
            if args.action == 'start':
                from .vm_reaper import started_by_hand
                started_by_hand(args.kind)  # idle passes leave it running until the Manager uses it
        else:
            result = getattr(vm, args.action)()
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        print(Redactor()(str(error)), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
