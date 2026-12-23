# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Existing Parallels guest transport; project adapters own suites and VM policy."""
import base64
import hashlib
import io
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import tarfile
import time
from uuid import UUID, uuid4

from .redaction import Redactor


from .linux_stage import STAGE, INSPECT_STAGE

OWNED = '''import json,pathlib,sys
path=pathlib.Path(sys.argv[1]); token=sys.argv[2]
if path.is_symlink() or path.resolve()!=path or path.name!=token or json.loads((path/'.manager-owned.json').read_text())['token']!=token:
 raise ValueError('Guest workspace ownership mismatch')
'''

WRITE = OWNED + '''
import base64,os
name=sys.argv[3]
if pathlib.Path(name).name!=name or name in ('','.','..'): raise ValueError('Invalid owned filename')
data=base64.b64decode(sys.stdin.buffer.read(),validate=True)
fd=os.open(path/name,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'wb') as output:
 output.write(data)
 os.fchown(output.fileno(),int(sys.argv[4]),int(sys.argv[5]))
'''

COLLECT = OWNED + '''
import base64,io,tarfile
stream=io.BytesIO()
with tarfile.open(fileobj=stream,mode='w:gz') as archive:
 for name in ('reports','source/test-results'):
  source=path/name
  if source.exists(): archive.add(source,arcname=name)
print(base64.b64encode(stream.getvalue()).decode())
'''

REMOVE = '''import pathlib,sys
if not pathlib.Path(sys.argv[1]).exists(): raise SystemExit(0)
''' + OWNED + '''
import fcntl,os,shutil,time
locks=[]
directory=path/'.manager-invocations'
if directory.is_symlink(): raise ValueError('Linked invocation directory')
try:
 stage_lock=path/'.manager-stage.lock'
 for lock in ([stage_lock] if stage_lock.exists() else [])+list(directory.glob('*.lock')):
  fd=os.open(lock,os.O_RDWR|os.O_NOFOLLOW);locks.append(fd)
  deadline=time.monotonic()+3
  while True:
   try:
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
   except BlockingIOError:
    if time.monotonic()>=deadline: raise ValueError('Guest invocation is active; cleanup deferred')
    time.sleep(.05)
 # Completion writers have retired. Keep proof of ownership until all content
 # is gone, so a failed removal can be inspected and retried safely.
 marker=path/'.manager-owned.json'
 for child in path.iterdir():
  if child==marker: continue
  if child.is_dir() and not child.is_symlink(): shutil.rmtree(child)
  else: child.unlink()
 marker.unlink()
 try: path.rmdir()
 except OSError:
  fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
  with os.fdopen(fd,'w') as output: json.dump(dict(token=token),output)
  raise
finally:
 for fd in locks: os.close(fd)
'''

CANCEL = OWNED + '''
import os,signal,time
record=path/'active.json'
if record.exists():
 data=json.loads(record.read_text()); pid=data['pid']
 if data['token']!=token: raise ValueError('Active process ownership mismatch')
 rows={}
 for entry in pathlib.Path('/proc').glob('[0-9]*/stat'):
  try:
   fields=entry.read_text().rsplit(')',1)[1].split()
   rows[int(entry.parent.name)]=(int(fields[1]),fields[19])
  except (OSError,ValueError,IndexError): pass
 owned={pid}
 while True:
  more={child for child,(parent,_) in rows.items() if parent in owned}-owned
  if not more: break
  owned.update(more)
 for sig in (signal.SIGTERM,signal.SIGKILL):
  for child in sorted(owned-{pid})+[pid]:
   try:
    current=pathlib.Path('/proc',str(child),'stat').read_text().rsplit(')',1)[1].split()[19]
    if child in rows and current==rows[child][1]: os.kill(child,sig)
   except (OSError,ValueError,IndexError): pass
  if sig==signal.SIGTERM: time.sleep(1)
'''


def staging_envelope(payload, runner):
    """Encode ``{"archive": ..., "runner": ...}`` exactly as ``json.dumps`` would, without text copies.

    Base64 needs no JSON escaping, so one join of the encoded bytes replaces the
    decoded str, the JSON str and its re-encoding: two fewer full-size copies.
    """
    return b''.join((b'{"archive": "', base64.b64encode(payload), b'", "runner": "', base64.b64encode(runner), b'"}'))


class ParallelsStartTimeout(subprocess.TimeoutExpired):
    """The exact guest was sent a start or resume request without acknowledgement."""

    def __init__(self, original, timeout):
        super().__init__(timeout.cmd, timeout.timeout, timeout.output, timeout.stderr)
        self.uuid = original['uuid']
        self.original_state = original['status']


class Parallels:
    """Host-side prlctl client: guest inventory, power and ownership-checked transport.

    Project adapters own the suites and VM policy that use it.
    """
    def __init__(self, executable=None):
        self.executable = executable or shutil.which('prlctl')
        if not self.executable:
            raise ValueError('Parallels command-line tools are unavailable. No hosted fallback was selected.')

    def inventory(self, *, attempts=3):
        """Return every registered guest as prlctl lists it in JSON.

        Listing is read-only, and prlctl can stall past its budget while the host is loaded,
        so a timed-out listing is asked again; the last timeout is raised.
        """
        for attempt in range(attempts):
            try:
                return json.loads(subprocess.check_output([self.executable, 'list', '--all', '--json'], timeout=30))
            except subprocess.TimeoutExpired:
                if attempt == attempts - 1:
                    raise

    def selected(self, selector):
        """Return the one inventory guest matching a name or UUID; otherwise raise ValueError."""
        matches = [item for item in self.inventory() if selector and
                   (selector == item['name'] or selector.strip('{}') == item['uuid'].strip('{}'))]
        if len(matches) != 1:
            raise ValueError('Select exactly one existing guest from the Parallels inventory.')
        return matches[0]

    def start(self, selector):
        """Start a stopped guest or resume a suspended owned one; return its prior inventory row.

        A running guest is left alone. Only this checkout's recorded dedicated guest is resumed; a
        guest in transition raises ValueError and an unacknowledged start ParallelsStartTimeout.
        """
        original = self.selected(selector)
        if original['status'] == 'suspended':
            from .vm import resume_dedicated_guest
            resume_dedicated_guest(original, client=self)
        elif original['status'] != 'running':
            if original['status'] != 'stopped':
                raise ValueError('Selected guest is busy; wait for its power transition to finish.')
            try:
                subprocess.run([self.executable, 'start', original['uuid']], check=True, timeout=120)
            except subprocess.TimeoutExpired as error:
                raise ParallelsStartTimeout(original, error) from error
        return original

    def command(self, selector, argv):
        """Build the prlctl exec argv for a guest UUID, shell-quoting every literal argument.

        An empty argv, a non-string or NUL-containing argument, or a non-UUID selector raises
        ValueError.
        """
        # prlctl joins Linux exec arguments for the guest shell. Quote *every*
        # literal argument at this transport boundary; UI strings are not scripts.
        if not argv or any(not isinstance(value, str) or '\x00' in value for value in argv):
            raise ValueError('Guest commands require structured literal arguments.')
        UUID(selector)
        return [self.executable, 'exec', selector, *(shlex.quote(value) for value in argv)]

    def powershell_command(self, selector):
        """Build the prlctl exec argv for a fixed PowerShell loader run as the signed-in user.

        Only the loader is in argv; it reads the script, values and data from the stdin envelope.
        """
        UUID(selector)
        # A large -EncodedCommand crosses cmd.exe's command-line limit inside
        # guest tools. Only this fixed loader is in argv. The authenticated
        # stdin envelope carries trusted adapter code and separately bound data.
        loader = "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';"
        loader += "$request=[Console]::In.ReadToEnd()|ConvertFrom-Json;$p=$request.values;"
        loader += "$transportInput=[Convert]::FromBase64String($request.data);& ([ScriptBlock]::Create($request.script))"
        encoded = base64.b64encode(loader.encode('utf-16le')).decode()
        return [self.executable, 'exec', selector, '--current-user', 'powershell.exe',
                '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded]

    @staticmethod
    def powershell_payload(script, values=None, data=None):
        """Encode a script, its values and base64 data as the loader's JSON stdin envelope."""
        return json.dumps(dict(script=script, values=values or {}, data=base64.b64encode(data or b'').decode())).encode()

    def powershell(self, selector, script, values=None, *, data=None, timeout=60):
        """Run a PowerShell script in the signed-in Windows guest session and return stdout bytes.

        Failures raise RuntimeError with redacted stderr. An empty failure is diagnosed read-only
        as a missing interactive user; the script is never retried or run as SYSTEM.
        """
        result = subprocess.run(self.powershell_command(selector),
                                input=self.powershell_payload(script, values, data), capture_output=True, timeout=timeout)
        if result.returncode:
            detail = Redactor()(result.stderr.decode('utf-8', errors='replace')[-3000:])
            if result.returncode == 1 and not result.stdout.strip() and not detail.strip():
                # Guest tools return an empty failure when --current-user has
                # no interactive session. Diagnose read-only; never execute the
                # requested script as SYSTEM or retry a possibly applied write.
                try:
                    session = subprocess.run([self.executable, 'exec', selector, 'query.exe', 'user'],
                                             capture_output=True, timeout=min(timeout, 10))
                    if session.returncode == 1 and b'No User exists' in session.stderr:
                        detail = 'No interactive Windows user is signed in; sign in to the selected test VM.'
                except (OSError, subprocess.SubprocessError):
                    pass  # Preserve the original transport failure if diagnosis is unavailable.
            raise RuntimeError(f'Windows guest command failed ({result.returncode}): ' + detail)
        return result.stdout

    def inspect_windows_workspace(self, selector, token):
        """Read one token-owned namespace without requiring an interactive login.

        This fixed inspection is separate from command execution: no caller code,
        tests, writes or automatic cleanup run under the guest service account.
        """
        import re
        if not isinstance(token, str) or not re.fullmatch(r'[a-f0-9]{32}', token):
            raise ValueError('Invalid workspace ownership token.')
        script = r'''
$common=[Environment]::GetFolderPath('CommonDocuments')
if (![IO.Path]::IsPathRooted($common)) { throw 'Common Documents namespace is unavailable.' }
$parent=Join-Path $common 'bm'
$root=Join-Path $parent $p.token
foreach($path in @($common,$parent,$root)) {
 if ((Test-Path -LiteralPath $path) -and
     ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
  throw 'Owned workspace namespace cannot be a reparse point.'
 }
}
$exists=Test-Path -LiteralPath $root
if ($exists) {
 $marker=Join-Path $root '.manager-owned.json'
 if (!(Test-Path -LiteralPath $marker) -or
     ((Get-Item -LiteralPath $marker -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
  throw 'Workspace ownership marker is missing or linked.'
 }
 $owner=Get-Content -LiteralPath $marker -Raw | ConvertFrom-Json
 if ($owner.token -ne $p.token) { throw 'Workspace ownership mismatch.' }
}
@{token=$p.token;workspace=$root;exists=[bool]$exists;owner_verified=[bool]$exists}|ConvertTo-Json -Compress
'''
        command = self.powershell_command(selector)
        command.remove('--current-user')
        result = subprocess.run(command, input=self.powershell_payload(script, dict(token=token)),
                                capture_output=True, timeout=20, check=True)
        record = json.loads(result.stdout)
        from pathlib import PureWindowsPath
        workspace = PureWindowsPath(record.get('workspace', ''))
        if (record.get('token') != token or type(record.get('exists')) is not bool
                or record.get('owner_verified') is not record['exists']
                or not workspace.is_absolute() or workspace.name != token or workspace.parent.name != 'bm'):
            raise ValueError('Invalid owned workspace inspection receipt.')
        return record

    def execute(self, selector, argv, *, data=None, timeout=60):
        """Run argv in the guest with optional stdin data and return stdout bytes.

        A non-zero exit raises RuntimeError with redacted stderr; nothing is retried.
        """
        result = subprocess.run(self.command(selector, argv), input=data, capture_output=True, timeout=timeout)
        if result.returncode:
            detail = Redactor()(result.stderr.decode('utf-8', errors='replace')[-3000:])
            raise RuntimeError(f'Guest command failed ({result.returncode}); verify guest tools and prerequisites. ' + detail)
        return result.stdout

    def execute_idempotent(self, selector, argv, *, data=None, timeout=60):
        """Caller guarantees safe replay, including after an unknown outcome."""
        for attempt in range(3):
            try:
                return self.execute(selector, argv, data=data, timeout=timeout)
            except RuntimeError as error:
                message = str(error)
                transient = '(255)' in message and any(detail in message for detail in
                    ('Invalid argument', 'Unable to open new session'))
                if attempt == 2 or not transient:
                    raise
                time.sleep(.5)

    def write_owned(self, selector, workspace, token, filename, data, uid, gid):
        """Write bounded command arguments plus an ASCII stdin payload."""
        if not filename or Path(filename).name != filename or filename in ('.', '..'):
            raise ValueError('Invalid owned filename.')
        self.execute_idempotent(selector, ['python3', '-c', WRITE, workspace, token,
            filename, str(uid), str(gid)], data=base64.b64encode(data))

    def run_owned(self, vm, workspace, token, uid, argv, environment, cancelled, *, timeout, progress=None):
        """Run argv through the token-owned workspace's guest helper and return its exit code.

        Cancellation or timeout cancels the owned process tree and returns 130 or 124. A transport
        exit 255 is reconciled through the same invocation, never rerun, for up to three attempts.
        """
        payload = base64.b64encode(json.dumps(dict(argv=argv, environment=environment)).encode()).decode()
        invocation = uuid4().hex
        command = ['python3', workspace + '/.manager-guest.py', workspace, token, str(uid),
                   '--invocation', invocation]
        # Older helpers reject this option before launching any child. Replays
        # are only admitted by the receipt-aware helper with the same token.
        started = time.monotonic()
        from .guest_progress import GuestHeartbeat
        heartbeat = GuestHeartbeat(progress, started)
        for attempt in range(3):
            if cancelled.is_set() or time.monotonic() - started > timeout:
                self.cancel(vm, workspace, token)
                return 130 if cancelled.is_set() else 124
            # Keep the transport alive until this adapter handles cancellation.
            # A signal to the adapter's process group must not tear down the
            # guest supervisor before its token-bound child is cancelled.
            process = subprocess.Popen(self.command(vm, command), stdin=subprocess.PIPE,
                                       start_new_session=True)
            try:
                try:
                    try:
                        process.stdin.write(payload.encode())
                    finally:
                        process.stdin.close()
                except BrokenPipeError:
                    # Guest tools can close stdin before reporting exit 255.
                    # Reconcile through the same invocation after collecting it.
                    pass
                while process.poll() is None:
                    heartbeat.emit('waiting')
                    if cancelled.is_set() or time.monotonic() - started > timeout:
                        self.cancel(vm, workspace, token)
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            process.terminate()
                        return 130 if cancelled.is_set() else 124
                    time.sleep(.1)
                if process.returncode != 255 or attempt == 2:
                    return process.returncode
                # Even a genuine child exit 255 is reconciled, never rerun: the
                # helper returns its saved result. Unknown admissions fail closed.
                heartbeat.emit('reconciling')
                time.sleep(.5)
            finally:
                if process.poll() is None:
                    self.cancel(vm, workspace, token)
                    process.terminate()
                    process.wait(timeout=2)

    def stage(self, selector, snapshot, workspace, token, uid, gid, *, members=None):
        """Transfer snapshot members and the guest helper to the owned workspace; return the digest.

        Members must stay inside the snapshot. A lost or timed-out transfer is reconciled against
        the staging receipt within one time budget instead of being re-extracted; a changed
        identity or unknown completion raises.
        """
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w:gz') as archive:
            if members is None:
                archive.add(snapshot, arcname='.')
            else:
                for name in members:
                    relative = Path(name)
                    if relative.is_absolute() or '..' in relative.parts:
                        raise ValueError('Source members must stay within the selected snapshot.')
                    archive.add(Path(snapshot) / relative, arcname=str(relative))
        payload = data.getvalue()
        digest = hashlib.sha256(payload).hexdigest()
        runner = Path(__file__).with_name('guest.py').read_bytes()
        envelope = staging_envelope(payload, runner)
        arguments = [workspace, token, digest, str(uid), str(gid), hashlib.sha256(runner).hexdigest()]
        deadline = time.monotonic() + 210
        def remaining():
            value = deadline - time.monotonic()
            if value <= 0:
                raise RuntimeError('Source staging completion is unknown; preserve the owned workspace for recovery.')
            return value
        for attempt in range(3):
            try:
                self.execute(selector, ['python3', '-c', STAGE, *arguments], data=envelope,
                             timeout=min(180, remaining()))
                return digest
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                transient = isinstance(error, subprocess.TimeoutExpired) or (
                    '(255)' in str(error) and any(message in str(error) for message in
                        ('Invalid argument', 'Unable to open new session')))
                late_admission = attempt > 0 and 'FileExistsError' in str(error)
                if not transient and not late_admission:
                    raise
                # A timeout is also an unknown outcome. Reconcile the exact
                # receipt before considering another deduplicated admission.
                while True:
                    try:
                        state = json.loads(self.execute(selector,
                            ['python3', '-c', INSPECT_STAGE, *arguments], timeout=min(10, remaining())))
                    except (RuntimeError, subprocess.TimeoutExpired) as observation:
                        unknown = isinstance(observation, subprocess.TimeoutExpired) or (
                            '(255)' in str(observation) and any(message in str(observation) for message in
                                ('Invalid argument', 'Unable to open new session')))
                        if not unknown:
                            raise
                        time.sleep(min(.2, remaining()))
                        continue
                    if state.get('state') == 'complete':
                        expected = dict(token=token, archive_sha256=digest, uid=uid, gid=gid,
                                        runner_sha256=arguments[-1])
                        if state.get('identity') != expected:
                            raise ValueError('Source staging completion identity changed.')
                        return digest
                    if state.get('state') == 'absent':
                        if attempt == 2:
                            raise error
                        time.sleep(min(.5, remaining()))
                        break
                    if state.get('state') != 'pending':
                        raise ValueError('Invalid source staging inspection state.')
                    time.sleep(min(.2, remaining()))
        raise RuntimeError('Source staging did not complete.')

    def collect(self, selector, workspace, token, destination):
        """Extract the owned workspace's reports and source test results into a new local folder."""
        raw = self.execute_idempotent(selector, ['python3', '-c', COLLECT, workspace, token], timeout=120)
        data = base64.b64decode(raw.strip(), validate=True)
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=False)
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
            archive.extractall(destination, filter='data')

    def cancel(self, selector, workspace, token):
        """Terminate the owned workspace's recorded process tree, TERM then KILL, after checks."""
        self.execute(selector, ['python3', '-c', CANCEL, workspace, token], timeout=30)

    def cleanup(self, selector, argv, *, timeout=60):
        """Run a caller's idempotent, ownership-checked cleanup command with transient retries."""
        # Only callers supplying idempotent, ownership-checked cleanup scripts
        # use this path. Never retry tests, uploads or arbitrary mutations.
        return self.execute_idempotent(selector, argv, timeout=timeout)

    def remove(self, selector, workspace, token):
        """Delete the token-owned workspace once active invocations release their locks.

        A missing workspace succeeds. The ownership marker is removed last and is restored when the
        folder cannot be removed, so a failed removal can be inspected and retried.
        """
        self.cleanup(selector, ['python3', '-c', REMOVE, workspace, token], timeout=30)

    def owned_exists(self, selector, workspace, token):
        """Return whether the workspace exists in the guest.

        An existing workspace that fails the ownership check makes the command raise RuntimeError.
        """
        code = '''import pathlib,sys
path=pathlib.Path(sys.argv[1])
if not path.exists(): print('false'); raise SystemExit(0)
''' + OWNED + "\nprint('true')\n"
        return self.execute_idempotent(selector, ['python3', '-c', code, workspace, token], timeout=30).strip() == b'true'

    def shutdown(self, selector):
        """Ask prlctl to stop the selected guest, waiting up to 120 seconds."""
        subprocess.run([self.executable, 'stop', selector], check=True, timeout=120)
