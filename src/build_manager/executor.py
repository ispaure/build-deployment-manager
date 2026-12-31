# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Bounded workflow orchestration, dependency gates and owned process cleanup."""
from contextlib import ExitStack, suppress
import ctypes
import errno
import json
import os
from pathlib import Path
from queue import Empty, Queue
import signal
import shutil
import subprocess
import sys
from threading import Event, Lock, Thread
from uuid import uuid4
import time

from commonUtils.runtime.streams import file_sha256
from commonUtils.runtime.operations import OperationCancelled
from .digests import digest_scope
from .event_stream import CHECKPOINT_SECONDS, event_callback
from .locking import workspace_lock
from .redaction import Redactor
from .run_recording import RunRecorder, sanitized_report, timestamp
from .scheduling import can_consider_phase, defer_for_review, skip_reason, final_status


def signal_group(group, sig):
    try:
        os.killpg(group, sig)
    except PermissionError:
        # Darwin can briefly report EPERM while an orphan group is reaped
        # after SIGTERM. Retry once; never hide a persistent permission error.
        time.sleep(.05)
        os.killpg(group, sig)


def stop_process(process, *, grace=1):
    """Ask the owned process tree to stop, wait up to ``grace`` seconds, then kill it."""
    if os.name == 'nt':
        _stop_windows_tree(process, grace)
    else:
        _stop_posix_group(process, grace)
    process.wait(timeout=5)


def _stop_windows_tree(process, grace):
    process.kill_tree()
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=grace)
    # A parent can exit before its descendants, leaving inherited output pipes
    # open. Always retire the owned tree, even after parent exit.
    process.kill_tree()


def _stop_posix_group(process, grace):
    with suppress(ProcessLookupError):
        signal_group(process.pid, signal.SIGTERM)
    # The wrapper can exit before a descendant finishes cooperative guest
    # cleanup. Its exit must not discard the declared process-group grace.
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        process.poll()  # Reap the wrapper so it doesn't keep the group alive.
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            break
        except PermissionError:
            # Darwin may report EPERM while terminated descendants are
            # being reaped. Keep waiting within the declared grace; the
            # final kill still exposes a persistent permission failure.
            pass
        time.sleep(min(.02, max(0, deadline - time.monotonic())))
    # A parent can exit before its descendants, leaving inherited output pipes
    # open. Always retire the owned process group, even after parent exit.
    with suppress(ProcessLookupError):
        signal_group(process.pid, signal.SIGKILL)


def copy_artifact(source, destination):
    """Clone on APFS so a retained package copy shares its blocks; otherwise copy the bytes.

    A clone is copy-on-write: later changes to the original never reach the retained copy.
    """
    if sys.platform == 'darwin':
        with suppress(AttributeError, OSError):
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.clonefile(os.fsencode(source), os.fsencode(destination), 0) == 0:
                return
    shutil.copyfile(source, destination)


MANAGER_CLI_ENVIRONMENT = 'BUILD_MANAGER_CLI'


def keep_install_receipt(phase, output):
    """Keep a passed device install's receipt with the run.

    Install receipts are written into the prepared workspace, which retention
    removes; the copy in ``device-installs/`` is what the Devices page reads. A
    receipt counts when device_inventory.recorded_install says so.
    """
    if phase.effect != 'deploy':
        return
    argv = [str(value) for value in phase.argv]
    if '--device' not in argv or '--receipt' not in argv:
        return
    try:
        receipt = Path(argv[argv.index('--receipt') + 1])
        if receipt.stat().st_size > 1_000_000:
            return
        data = json.loads(receipt.read_text(encoding='utf-8'))
        device = argv[argv.index('--device') + 1]
        from .device_inventory import recorded_install
        if not recorded_install(data, device):
            return
        from .profiles import save_json
        folder = Path(output) / 'device-installs'
        save_json(folder / (phase.id + '.json'), dict(data, device=data.get('device') or device,
                                                      installed_at=timestamp()))
    except (IndexError, OSError, UnicodeError, ValueError):
        pass  # the install itself passed; only the Devices page loses this record


def manager_cli(executable=None):
    """The running Manager's ``build-manager`` launcher, beside its interpreter, or None."""
    launcher = Path(executable or sys.executable).with_name('build-manager.exe' if os.name == 'nt' else 'build-manager')
    return str(launcher) if launcher.is_file() else None


def phase_environment(phase):
    """The child environment: the host's, minus worker reservations, plus the phase's own.

    ``BUILD_MANAGER_CLI`` names the running Manager's command, so project tooling
    can ask it for services, such as ``simulator lease``, without importing it.
    ``BUILD_MANAGER_VM_HOME`` names the checkout that owns the dedicated test VMs.
    ``BUILD_MANAGER_HOME`` names the running Manager's checkout and ``BUILD_MANAGER_PYTHON`` its
    interpreter, for project scripts that use ``build_manager.buildkit``: a captured workspace has
    no Manager beside it.
    """
    from .identity import REVISION_ENVIRONMENT
    from .test_workers import ENV_PLATFORM, ENV_WORKERS, ENV_RESERVED
    # A nested run names only its own plan's revision.
    environment = {key: value for key, value in os.environ.items()
                   if key not in {ENV_PLATFORM, ENV_WORKERS, ENV_RESERVED, *REVISION_ENVIRONMENT.values()}}
    cli = manager_cli()
    if cli:
        environment[MANAGER_CLI_ENVIRONMENT] = cli
    from .vm import VM_HOME_ENVIRONMENT, vm_home
    # Steps may run a pinned copy of this package; ownership receipts stay with this checkout.
    environment[VM_HOME_ENVIRONMENT] = str(vm_home())
    from . import buildkit
    environment[buildkit.HOME_ENVIRONMENT] = str(buildkit.home())
    environment[buildkit.PYTHON_ENVIRONMENT] = sys.executable
    from . import host_tools
    # The Manager's pinned Node, the Android SDK and a JDK, found the same way for every project.
    environment.update(host_tools.environment(environment))
    environment.update(phase.environment)
    # Logs and structured progress are decoded as UTF-8. Redirected Python
    # output otherwise defaults to the Windows code page and loses Unicode.
    environment.setdefault('PYTHONIOENCODING', 'utf-8')
    environment['BUILD_MANAGER_TEST_PROGRESS'] = '1'
    return environment


CACHE_FOLDERS = {'PYTHONPYCACHEPREFIX': 'pycache', 'RUFF_CACHE_DIR': 'ruff-cache', 'MYPY_CACHE_DIR': 'mypy-cache'}


def cache_environment(workspace):
    """Variables that keep tool caches under the project's ``tmp/`` instead of its source folders.

    The project's ``tmp/`` is the one above the run's ``tmp/build-manager`` workspace; a run kept
    elsewhere uses ``caches`` beside its workspace. pytest's cache goes there too, through
    ``PYTEST_ADDOPTS``. A step's own values win.
    """
    workspace = Path(workspace)
    folder = next((parent.parent / 'caches' for parent in workspace.parents
                   if parent.name == 'build-manager' and parent.parent.name == 'tmp'), workspace.parent / 'caches')
    values = {name: str(folder / child) for name, child in CACHE_FOLDERS.items()}
    addopts = os.environ.get('PYTEST_ADDOPTS', '')
    if 'cache_dir' not in addopts:
        import shlex
        values['PYTEST_ADDOPTS'] = f'{addopts} -o {shlex.quote("cache_dir=" + str(folder / "pytest-cache"))}'.strip()
    return values


def declared_artifact_name(source):
    """The name a project declared for an artifact: its path under the prepared ``artifacts``
    folder (command projects declare names relative to it), else its file name. The copy in
    the run is stored as ``<step>-<index><suffix>``; ``artifacts/index.json`` maps the two."""
    source = Path(source)
    for depth, parent in enumerate(source.parents):
        if depth >= 4:
            break
        if parent.name == 'artifacts':
            return source.relative_to(parent).as_posix()
    return source.name


def launch_phase_process(phase, environment, launch=None):
    """Start the phase command in its own process group, recording launch intent and outcome."""
    if launch is not None:
        launch('launching')  # Durable intent must precede every constructor.
    if os.name == 'nt':
        from .windows_process import WindowsProcess
        # This constructor may fail after ResumeThread. Without explicit
        # backend proof, even a constructor exception remains uncertain.
        process = WindowsProcess(list(phase.argv), cwd=phase.cwd, env=environment)
    else:
        try:
            process = subprocess.Popen(list(phase.argv), cwd=phase.cwd, env=environment,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as error:
            # Child exec/chdir rejection carries the requested filename.
            # A generic parent pipe/descriptor error may follow fork, so
            # an OSError alone is never evidence that no command ran.
            rejected = (error.errno in {errno.ENOENT, errno.EACCES, errno.ENOEXEC, errno.ENOTDIR}
                        and error.filename in {phase.argv[0], phase.cwd})
            if rejected and launch is not None:
                launch('not_started')
            raise
    if launch is not None:
        launch('started')
    return process


def open_run_report(plan, output, *, engine, resume, engine_review, preset=None):
    """The run report to continue (resume) or a fresh one, plus any reviewed engine migration."""
    from .identity import engine_change, engine_review_identity
    if resume:
        from .history import read_report
        from .run_retirement import require_resumable
        report = read_report(output/'result.json')
        require_resumable(report)
        if report.get('plan_identity') != plan.identity:
            raise ValueError('Retained plan identity changed; preserve the original run.')
    else:
        report = dict(schema=1, engine=engine, project=plan.project, operation=plan.operation,
                      plan_identity=plan.identity, source=plan.source, backend=plan.backend,
                      started_at=timestamp(), status='queued', phases=[])
        if preset is not None:
            # Descriptive only: which saved or suggested preset the choices came from.
            if not isinstance(preset, str) or not preset.strip() or len(preset) > 100:
                raise ValueError('A preset label must be 1–100 characters.')
            report['preset'] = preset.strip()
    if not resume:
        plan.save(output/'plan.json')
    migration = None
    change = engine_change(report.get('engine'), engine) if resume else None
    if change is not None and not change['review'] and engine_review is None:
        # Only documentation, tests or scratch changed in the Manager checkout: nothing the run executes.
        migration = dict(previous=report['engine'], current=engine, identity=None, reviewed_at=timestamp(),
                         unused_changes=change['unused'])
    elif change is not None and change['review']:
        digest = engine_review_identity(report['engine'], engine)
        if engine_review != digest:
            raise ValueError('Manager/dependency identity changed; inspect review and supply its engine review identity, or start a new run.')
        migration = dict(previous=report['engine'], current=engine, identity=digest,
                         reviewed_at=timestamp())
    elif engine_review is not None:
        raise ValueError('Engine review does not match a pending engine change.')
    return report, migration


def update_workflow_holds(plan, output, report):
    """Hold the workspace and artifacts while a run awaits review or is uncertain; else release."""
    from .retention import release_workflow_hold, set_workflow_hold
    owner = str(output.resolve())
    if report['status'] in {'awaiting_review','unknown'}:
        paths = {str(Path(plan.workspace)), str(output)}
        paths.update(str(Path(value).parent) for phase in plan.phases for value in phase.artifacts if Path(value).exists())
        paths.update(str(Path(value).with_suffix('')) for value in plan.resource_locks if Path(value).with_suffix('').is_dir())
        report['holds'] = sorted(set(report.get('holds', ())) | paths)
        for path in report['holds']:
            set_workflow_hold(path, owner)
    else:
        for path in report.get('holds', ()):
            release_workflow_hold(path, owner)
        report['holds'] = []


def report_signature(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_ctime_ns


class Executor:
    """Run a Plan's phases in dependency order, recording ``result.json`` as it goes.

    The executor owns child process groups, resource leases, cancellation and
    resume; it never decides project policy. ``event`` receives progress
    dictionaries on executor threads.
    """

    def __init__(self, *, cancelled=None, event=None, event_format='snapshot',
                 resource_directory=None, evidence_directory=None):
        self.cancelled = cancelled if cancelled is not None else Event()
        self.event = event_callback(event, event_format) or (lambda value: None)
        self.compact_events = event is not None and event_format == 'compact'
        self.resource_directory = resource_directory
        self.evidence_directory = evidence_directory
        self.project = None
        # Devices whose install already asked someone to unlock or wake them in this run.
        self.announced_devices = set()
        self.device_lock = Lock()
        # Latest device notice per running step (None once it goes on), for the saved report.
        self.live_device_notices = {}
        # Steps whose tool takes its own slots (step_slots): step ID -> what releases the
        # executor's hold once the tool says it owns them.
        self.handoffs = {}
        # Running steps that hold no slot while they wait outside this Mac; they don't count
        # toward the plan's max_workers. Guarded by device_lock.
        self.idle_steps = set()

    def run(self, plan, output, *, confirmed=False, resume=False, approvals=(), reconcile=None, engine_review=None, retry_failed=True,
            preset=None):
        """Execute ``plan`` into the ``output`` run directory and return the final report.

        External effects need ``confirmed=True``; ``resume=True`` continues an existing run
        directory. Every report write happens under the run's supervisor lock.
        """
        from .identity import capture_engine_source_identity
        from .models import Plan
        from .workflows import EXTERNAL
        plan = Plan.from_data(plan.data())
        # Phases inherit the project name so Manager helpers can label what they create.
        self.project = plan.project
        # Managed tools the project declares; each step installs any missing at its pin first.
        self.host_tools = tuple(plan.adapter.get('host_tools') or ())
        # The project's place in the host-wide line for work classes (see work_queue).
        self.priority = plan.adapter.get('priority') or None
        self.work_limits = dict(plan.adapter.get('work_limits') or {})
        if not resume and not retry_failed:
            raise ValueError('Retaining failed phases requires resuming an existing run.')
        requires_confirmation = plan.effect in EXTERNAL or plan.settings.get('authorize_deliveries_at_start') is True
        if requires_confirmation and not confirmed:
            raise ValueError('This operation requires explicit confirmation after reviewing the plan.')
        engine = capture_engine_source_identity()
        if not engine['manager'].get('commit') or not engine['commonUtils'].get('commit'):
            raise ValueError('Execution requires an identifiable manager Git checkout and initialized commonUtils; install it explicitly with pip install --no-deps -e PATH.')
        output = Path(output)
        if not resume:
            output.mkdir(parents=True, exist_ok=False, mode=0o700)
        elif not output.is_dir():
            raise ValueError('Retained run directory is missing.')
        # Admission, report reads, recovery and all report writes share one
        # supervisor lock. A rejected second controller must not save a stale
        # failure over the active controller's report.
        # Dependencies' artifacts are re-verified whenever a dependent step is
        # admitted; the digest scope hashes each unchanged file only once per run.
        from . import activity
        with workspace_lock(output / 'supervisor.lock'), digest_scope(), activity.Record(
                activity.RUNS, state='running', project=plan.project, project_id=plan.adapter.get('project_id') or '',
                checkout=plan.adapter.get('checkout') or '', operation=plan.operation, output=str(output.resolve())):
            report = self._run_locked(plan, output, engine=engine, resume=resume,
                approvals=approvals, reconcile=reconcile, engine_review=engine_review, retry_failed=retry_failed,
                preset=preset)
            from .kept_builds import keep
            try:
                keep(output / 'result.json')
            except Exception:  # a convenience copy never changes a run's outcome
                pass
            return report

    def _run_locked(self, plan, output, *, engine, resume, approvals, reconcile, engine_review, retry_failed, preset=None):
        from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
        from .resources import HostResourceSlots
        from .test_workers import admitted_environment
        from .workflows import EXTERNAL, recover_phase_records, retained_phase_records, review_identity, verify_artifacts
        report, migration = open_run_report(plan, output, engine=engine, resume=resume,
                                            engine_review=engine_review, preset=preset)
        recorder = RunRecorder(output, report, plan.secret_environment, resume=resume)
        resources = HostResourceSlots(getattr(self, 'resource_directory', None))
        def execute(phase):
            # The journal belongs to this operation attempt, not elapsed time or
            # missing logs. Each worker writes only its own atomic record.
            launch_state = 'unknown'
            launch_record = phase.id + '.' + rows[phase.id]['operation_id'] + '.launch.json'
            def record_launch(state):
                nonlocal launch_state
                from .profiles import save_json
                # Fail closed if persistence itself fails at a launch boundary.
                launch_state = 'unknown'
                save_json(output / launch_record, dict(schema=1, phase=phase.id,
                    operation_id=rows[phase.id]['operation_id'], state=state))
                launch_state = state
            work_class, queued, jobs_cap = '', 0.0, 0
            try:
                record_launch('not_started')
                from dataclasses import replace
                from .identity import revision_environment
                from .workflows import transitive_dependency_ids
                # Captures have no .git: name the plan's revision for build stamps.
                phase = replace(phase, environment={**revision_environment(plan.source),
                                                    **cache_environment(plan.workspace), **phase.environment})
                if phase.effect in EXTERNAL:
                    artifacts=[artifact for name in transitive_dependency_ids(plan,phase.id) for artifact in rows[name].get('artifacts',[])]
                    phase=replace(phase,environment=dict(phase.environment,
                        BUILD_MANAGER_APPROVED_PLAN=plan.identity,BUILD_MANAGER_APPROVED_ARTIFACTS=json.dumps(artifacts),
                        BUILD_MANAGER_OPERATION_ID=rows[phase.id]['operation_id']))
                # The step's host-wide work class queues with every run and slot job.
                from .scheduler import held, holding, limits, phase_class, requirement, ticket
                requirements, capacities = dict(phase.resources), dict(plan.capacities)
                work_class = phase_class(phase)
                if work_class:
                    # A run started inside a slot of this class (slot -- build-manager run) reuses it.
                    if work_class not in held():
                        extra, ceilings = requirement(work_class, resources.directory)
                        requirements.update(extra)
                        capacities.update(ceilings)
                    phase = replace(phase, environment={**phase.environment, **holding(work_class)})
                from .work_queue import LIMITS_ENVIRONMENT, PRIORITY_ENVIRONMENT
                # A slot job the step starts waits at the step's priority, within its project's limits.
                inherited = {PRIORITY_ENVIRONMENT: self.priority} if self.priority else {}
                if self.work_limits:
                    inherited[LIMITS_ENVIRONMENT] = json.dumps(self.work_limits, sort_keys=True)
                if inherited:
                    phase = replace(phase, environment={**inherited, **phase.environment})
                # Queueing for shared slots is not running: phase.timeout starts at launch.
                queued_at = time.monotonic()
                admitted = phase

                def admit(stack):
                    """Join the host's line and take the step's slots into ``stack``."""
                    place = ticket(resources.directory, project=self.project, priority=self.priority,
                                   work_limits=self.work_limits, label=admitted.id)
                    stack.enter_context(resources.acquire(requirements, capacities, cancelled=self.cancelled,
                        limits=limits(resources.directory), ticket=place, timeout=None,
                        event=lambda value: self.event(dict(value, phase=admitted.id)), cleanup=admitted.always,
                        validate=lambda: admitted_environment(admitted, plan, resources.directory)))
                from . import step_slots
                with ExitStack() as admission:
                    admit(admission)
                    queued = time.monotonic() - queued_at
                    phase = replace(phase, environment=admitted_environment(phase, plan, resources.directory))
                    if requirements and step_slots.owns(phase):
                        # The step's tool takes these itself while it works and lets them go while it
                        # waits on a device or App Store Connect (step_slots); its "owned" line releases ours.
                        phase = replace(phase, environment={**phase.environment, step_slots.ENVIRONMENT: step_slots.spec(
                            requirements, capacities, directory=resources.directory, project=self.project,
                            priority=self.priority, limits=self.work_limits, label=phase.id)})
                        with self.device_lock:
                            self.handoffs[phase.id] = admission.close
                    from .scheduler import parallelism
                    # While the host is busy, the step's own parallel tools start fewer jobs.
                    phase, jobs_cap = parallelism(phase, resources.directory)
                    from .evidence_cache import EvidenceCache
                    from .infrastructure_recovery import execute as recover_infrastructure
                    def run_attempt(command, directory):
                        row = attempt(command, directory)
                        from . import host_load
                        if not (row['status'] == 'timeout' and row.get('starved')
                                and phase.effect in host_load.RETRY_EFFECTS and not self.cancelled.is_set()):
                            return row
                        # Starved, not stuck: keep this attempt's log, wait for the host to calm, retry once.
                        first_log = phase.id + '.starved.log'
                        try:
                            os.replace(directory / row['log'], directory / first_log)
                        except OSError:
                            first_log = ''
                        def say(message):
                            self.event(dict(type='phase', id=phase.id, status='retrying', message=message))
                        say('Timed out while the host was overloaded; retrying once when it calms.')
                        # Waiting for the load to fall uses nothing: the step holds no slot meanwhile.
                        admission.close()
                        if not host_load.wait_for_calm(self.cancelled.is_set, say):
                            row['error'] += ' The load stayed high, so it was not retried.'
                            return row
                        admit(admission)  # back in line for the retry
                        retried = attempt(command, directory)
                        retried['starved_retry'] = dict(seconds=row['seconds'], host_load=row['host_load'],
                                                        log=first_log)
                        return retried
                    def attempt(command, directory):
                        if not phase.infrastructure_recovery:
                            return self.run_phase(command, directory, plan.secret_environment, launch=record_launch)
                        first_event = True
                        def relay(value):
                            nonlocal first_event
                            value = dict(value)
                            if first_event:
                                # UI facts merge partial events. New attempts and
                                # hooks must not inherit the previous test inventory.
                                value.update(tests=[], live_tests=[], test_files=[], artifacts=[],
                                    observed_test_failures=[], tests_provisional=True,
                                    current_test=None, error='', summary='', cleanup_error='',
                                    exit_code=None, recovery={})
                                first_event = False
                            if value.get('log'):
                                value['log'] = (directory / value['log']).relative_to(output.resolve()).as_posix()
                            self.event(value)
                        return self.run_phase(command, directory, plan.secret_environment, event=relay, launch=record_launch)
                    row = EvidenceCache(self.evidence_directory).reuse_or_run_phase(phase, output,
                        lambda: recover_infrastructure(phase, output, run_attempt,
                            cancelled=self.cancelled.is_set, event=self.event),
                        cancelled=self.cancelled.is_set)
            except (OSError, ValueError, RuntimeError, OperationCancelled) as error:
                row = dict(id=phase.id,required=phase.required,status='cancelled' if self.cancelled.is_set() or isinstance(error, OperationCancelled) else 'failed',
                           error=Redactor()(str(error)),seconds=0)
            finally:
                with self.device_lock:
                    self.handoffs.pop(phase.id, None)
                    self.idle_steps.discard(phase.id)
            row.update(launch_state=launch_state, launch_record=launch_record)
            if work_class:
                row['work_class'] = work_class
            if jobs_cap:
                # The host was busy at launch, so the step's parallel tools were capped at this many jobs.
                row['jobs_capped'] = jobs_cap
            if queued >= 0.1:
                # Seconds it waited for its work class or resource slots before launching.
                row['queued_seconds'] = round(queued, 1)
            if row['status'] != 'passed' and launch_state == 'not_started':
                row['retryable'] = True
            if row['status'] == 'passed':
                keep_install_receipt(phase, output)
            return row
        try:
            with ExitStack() as locks:
                from .retention import lease
                locks.enter_context(lease(output))
                locks.enter_context(lease(plan.workspace))
                locks.enter_context(workspace_lock(Path(plan.workspace) / 'operation.lock'))
                locks.enter_context(resources.acquire(plan.resources,plan.capacities,cancelled=self.cancelled,
                    timeout=max(phase.timeout for phase in plan.phases),
                    event=lambda value:self.event(dict(value,phase='workflow')), cancel_before_admission=False))
                for resource in sorted(set(plan.resource_locks)):
                    locks.enter_context(workspace_lock(resource))
                previous = recover_phase_records(plan,report,reconcile=reconcile,preserve_unknown=True) if resume else []
                rows = retained_phase_records(plan, previous, retry_failed=retry_failed)
                if migration is not None:
                    migration['retained_phases'] = list(rows)
                    report.setdefault('engine_history', []).append(migration)
                    report['engine'] = engine
                # Previous admission errors belong to their retained attempt,
                # not the current run after successful resource admission.
                report.pop('error', None)
                report['status'] = 'running'
                report['phases'] = list(rows.values())
                report['attempt_started_at'] = recorder.attempt_started_at
                recorder.save()
                from .cancellation import cancellable_attempt
                poll_cancellation = locks.enter_context(cancellable_attempt(output, plan.identity, engine, self.cancelled))
                pending = [phase for phase in plan.phases if phase.id not in rows]
                running = {}
                deferred = set()
                retry_not_before_by_phase = {}
                retry_history = {row['id']: row['retry_attempts'] for row in previous if row.get('retry_attempts')}
                from .step_slots import owns
                # A step idling outside this Mac frees its worker for the plan's other steps, so the
                # pool has a thread for each step that may idle beside max_workers busy ones.
                idlers = sum(1 for phase in plan.phases if owns(phase))
                with ThreadPoolExecutor(max_workers=min(64, plan.max_workers + idlers)) as pool:
                    while pending or running:
                        poll_cancellation()
                        changed = False
                        for phase in list(pending):
                            with self.device_lock:
                                idle = sum(1 for active, _ in running.values() if active.id in self.idle_steps)
                            if len(running) - idle >= plan.max_workers:
                                break
                            if not can_consider_phase(phase,
                                    running=tuple(active for active, _ in running.values()),
                                    pending=pending, rows=rows, max_workers=plan.max_workers,
                                    retry_not_before_by_phase=retry_not_before_by_phase, now=time.monotonic(),
                                    cancelled=self.cancelled.is_set(), deferred=deferred):
                                continue
                            if defer_for_review(phase, rows, deferred=deferred,
                                    cancelled=self.cancelled.is_set()):
                                # Leave no terminal row to preserve on --no-retry-failed.
                                # Cleanup may finish this attempt while these steps await review.
                                deferred.add(phase.id)
                                pending.remove(phase)
                                changed = True
                                continue
                            reason = skip_reason(phase, rows, cancelled=self.cancelled.is_set())
                            row = None
                            effect = phase.effect if phase.effect!='inherit' else plan.effect
                            if reason:
                                row = dict(id=phase.id, required=phase.required, status='skipped',
                                           reason=reason, seconds=0)
                            elif not phase.always:
                                try:
                                    for dependency in phase.dependencies:verify_artifacts(rows[dependency])
                                    if phase.effect in EXTERNAL:
                                        identity = review_identity(plan,phase.id,list(rows.values()))
                                        if phase.approval_required and not any(a.step==phase.id and a.identity==identity for a in approvals):
                                            row = dict(id=phase.id,required=phase.required,status='awaiting_review',
                                                       reason='Review exact retained artifacts and destination before this effect.',seconds=0)
                                except (OSError,ValueError) as error:
                                    row = dict(id=phase.id,required=phase.required,status='failed',error=str(error),seconds=0)
                            pending.remove(phase)
                            changed = True
                            if row is not None:
                                rows[phase.id] = row
                                self.event(dict(type='phase', **row))
                            else:
                                rows[phase.id]=dict(id=phase.id,required=phase.required,status='running',effect=effect,operation_id=str(uuid4()),
                                                   started_at=timestamp())
                            report['phases']=[rows[p.id] for p in plan.phases if p.id in rows]
                            # Persist the outcome or, for a started phase, its intent before
                            # any child or remote request can start. One save per admission:
                            # each save re-redacts and fsyncs the whole report.
                            recorder.save()
                            if row is None:
                                running[pool.submit(execute,phase)]=(phase,effect)
                        if running:
                            done,_=wait(running,timeout=.05,return_when=FIRST_COMPLETED)
                            self.save_device_waits(rows, recorder)
                            for future in done:
                                phase, effect = running.pop(future)
                                row = future.result()
                                row['operation_id']=rows[phase.id]['operation_id']
                                row['effect']=effect
                                if (row['status'] == 'failed' and row.get('exit_code') in phase.retry_exit_codes
                                        and not self.cancelled.is_set()):
                                    history = retry_history.setdefault(phase.id, [])
                                    attempt_log = output / (phase.id + '.retry-' + str(len(history) + 1) + '.log')
                                    if row.get('log') and (output / row['log']).exists():
                                        (output / row['log']).replace(attempt_log)
                                        row['log'] = attempt_log.name
                                    history.append(dict(row))
                                    row.update(status='retrying', retry_count=len(history), retry_delay=phase.retry_delay,
                                               retry_attempts=history,
                                               reason='Temporarily unavailable; retrying automatically. Independent work continues.')
                                    retry_not_before_by_phase[phase.id] = time.monotonic() + phase.retry_delay
                                    pending.append(phase)
                                elif phase.id in retry_history:
                                    row.update(retry_count=len(retry_history[phase.id]), retry_attempts=retry_history[phase.id])
                                from .pending_installs import proves_nothing_installed
                                if (row['status'] == 'failed' and row.get('launch_state') == 'started'
                                        and (row.get('exit_code') in phase.not_performed_exit_codes
                                             or proves_nothing_installed(phase, row))):
                                    # The step's own tool proved the device took nothing: retry, not reconcile.
                                    row.update(retryable=True, not_performed=True)
                                elif (effect in EXTERNAL and row['status'] != 'passed'
                                        and row.get('launch_state') != 'not_started'):
                                    row['status'] = 'unknown'
                                rows[phase.id] = row
                                self.event(dict(type='phase', **row))
                                changed = True
                        if not changed and not running and pending:
                            if any(p.id in retry_not_before_by_phase for p in pending) and not self.cancelled.is_set():
                                if any(row['status'] == 'awaiting_review' for row in rows.values()):
                                    break  # Return ready approvals while offline recipients remain pending.
                                self.cancelled.wait(.05)
                            else:
                                raise RuntimeError('Workflow dependencies cannot make progress.')
                        if changed:
                            report['phases']=[rows[p.id] for p in plan.phases if p.id in rows]
                            recorder.save()
                report['status'] = final_status(plan, rows, cancelled=self.cancelled.is_set())
                from .pending_installs import record as record_pending
                # Installs a locked or absent device kept from happening, beside a build that passed.
                record_pending(plan, report)
                update_workflow_holds(plan, output, report)
                recorder.record_attempt_completion(retry_failed=retry_failed)
                recorder.save()
        except (OSError, ValueError, RuntimeError) as error:
            from .run_retirement import RetiredRunError
            if isinstance(error, RetiredRunError):
                raise
            uncertain=any(row.get('status') in {'unknown','running'} and row.get('effect') in EXTERNAL for row in report['phases'])
            report.update(status='unknown' if uncertain else 'cancelled' if self.cancelled.is_set() else 'failed', error=Redactor()(str(error)))
            recorder.record_attempt_completion(retry_failed=retry_failed)
            recorder.save()
        self.event(dict(type='finished', status=report['status'], seconds=report['seconds']))
        return report

    def _ingest_artifacts(self, phase, row, output, streamed_cases, json_reports, redact, report_redactor):
        """Copy and verify this attempt's declared artifacts; final JUnit replaces live tests."""
        from .test_results import read_junit
        # Final retained evidence replaces interim snapshots; it must
        # never append duplicate tests or trust the live snapshot.
        row.pop('tests', None)
        row['live_tests'] = []
        row['tests_provisional'] = False
        row['artifacts'] = []
        directory = output / 'artifacts'
        directory.mkdir(exist_ok=True)
        files_by_case = {}
        for file, classname, name in streamed_cases:
            files_by_case.setdefault((classname, name), set()).add(file)
        for index, value in enumerate(phase.artifacts):
            source = Path(value)
            if not source.is_file():
                if row['status'] == 'passed':
                    row.update(status='failed', error=redact('Expected prepared artifact/report is missing: ' + source.name))
                continue
            kind = phase.artifact_types.get(value, 'file')
            if kind == 'json' and report_signature(source) == json_reports[source]:
                # Declared JSON sidecars can contain failure timing. A
                # stale file is not evidence from this attempt.
                if row['status'] == 'passed':
                    row.update(status='failed', error=redact('Expected a fresh JSON report: ' + source.name))
                continue
            if row['status'] != 'passed' and kind not in ('junit', 'json'):
                continue
            destination = directory / f'{phase.id}-{index}{source.suffix}'
            copy_artifact(source, destination)
            cancelled = self.cancelled.is_set if not phase.always else lambda: False
            row['artifacts'].append(dict(path=str(destination), original_path=str(source.resolve()), kind=kind,
                                         name=declared_artifact_name(source),
                                         sha256=file_sha256(destination, cancelled=cancelled)))
            if kind == 'junit':
                try:
                    cases = sanitized_report(read_junit(destination), report_redactor)
                except (OSError, ValueError) as error:
                    row.update(status='failed', error=redact(str(error)))
                    continue
                for case in cases:
                    files = files_by_case.get((case['classname'], case['name']), ())
                    if len(files) == 1:
                        case['file'] = next(iter(files))
                row.setdefault('tests', []).extend(cases)
                if any(case['status'] in {'failed', 'error'} for case in cases):
                    row.update(status='failed', error='JUnit report contains failing tests.')
                elif getattr(phase, 'skipped_tests', 'allow') == 'fail' and row['status'] == 'passed':
                    from .models import unexpected_skips
                    skipped = unexpected_skips(cases, getattr(phase, 'expected_skips', ()))
                    if skipped:
                        reasons = sorted({case['message'].splitlines()[0][:200] for case in skipped if case['message']})
                        row.update(status='failed', error=redact(
                            f'{len(skipped)} test(s) skipped, and this step does not allow '
                            + ('these skips' if phase.expected_skips else 'skips')
                            + (': ' + '; '.join(reasons[:5]) if reasons else '.')))

    def device_notice(self, phase, row, notice, emit):
        """Keep a device install's latest notice on its record; announce each device once per run."""
        row['device_notice'] = notice
        with self.device_lock:
            first = notice['kind'] == 'waiting_for_device' and notice['udid'] not in self.announced_devices
            self.announced_devices.add(notice['udid'])
            self.live_device_notices[phase.id] = notice if notice['kind'] == 'waiting_for_device' else None
        if first:
            emit(dict(type='waiting_for_device', phase=phase.id, device=notice['device'], udid=notice['udid'],
                      reason=notice['reason'], action=notice['action'], wait_seconds=notice['wait_seconds']))

    def step_slots_changed(self, phase, slots, marker, redact, emit):
        """A step's tool took, queued for or gave back its slots (step_slots): track and show it."""
        was_queued = slots.queued_since is not None
        state = slots.update(marker)
        with self.device_lock:
            if slots.idle:
                self.idle_steps.add(phase.id)
            else:
                self.idle_steps.discard(phase.id)
        if state == 'queued' and not was_queued:
            # The same waiting event an executor-held slot gives, so windows show what it waits for.
            emit(dict(type='waiting', phase=phase.id, reason=redact(marker.get('reason') or 'Waiting for a slot'),
                      resource=redact(marker.get('resource') or ''), amount=1, capacity=0))
        elif state == 'working' and was_queued:
            emit(dict(type='phase', id=phase.id, status='running'))

    def save_device_waits(self, rows, recorder):
        """Put each running step's wait for a device on its saved row, so History and the
        project list can say which device to unlock while the step waits."""
        with self.device_lock:
            notices, self.live_device_notices = self.live_device_notices, {}
        changed = False
        for step, notice in notices.items():
            row = rows.get(step)
            if not row or row.get('status') != 'running':
                continue
            if notice is None:
                changed = row.pop('device_wait', None) is not None or changed
            else:
                row['device_wait'] = dict(device=notice['device'], action=notice['action'],
                                          reason=notice['reason'], since=timestamp())
                changed = True
        if changed:
            recorder.save()

    def run_phase(self, phase, output, secret_environment, *, event=None, launch=None):
        emit = self.event if event is None else event
        row = dict(id=phase.id, required=phase.required, kind=phase.kind,
                   started_at=timestamp(), status='running', log=phase.id + '.log')
        opening = dict(type='phase', **row)
        if self.compact_events:
            opening.update(_test_inventory_reset=True, tests=[], live_tests=[], test_files=[],
                           current_test=None, tests_provisional=True)
        emit(opening)
        started = time.monotonic()
        from . import host_tools
        setup = []
        if getattr(self, 'host_tools', ()):
            try:
                installed = host_tools.ensure(self.host_tools, setup.append)
            except (OSError, ValueError, RuntimeError) as error:
                message = Redactor()(str(error))
                try:
                    (output / row['log']).write_text('\n'.join((*setup, message)) + '\n', encoding='utf-8')
                except OSError:
                    pass
                row.update(status='failed', error=message, seconds=time.monotonic() - started,
                           finished_at=timestamp(), current_test=None, summary=message)
                return row
            if installed:
                row['host_tools_installed'] = installed
                emit(dict(type='phase', id=phase.id, status='running', log=opening['log'],
                          host_tools_installed=installed))
        environment = phase_environment(phase)
        from .host_load import LoadTracker
        load = LoadTracker()
        tools = host_tools.used(environment)
        if tools:
            # Which Node the step ran: the Manager's pin, or a fallback found on PATH.
            row['host_tools'] = tools
        if self.project:
            from .simulator_ledger import PROJECT_ENVIRONMENT
            environment.setdefault(PROJECT_ENVIRONMENT, self.project)
        secrets = [environment.get(name) for name in secret_environment]
        redact = Redactor(secrets)
        report_redactor = Redactor(secrets)
        messages = Queue(maxsize=128)
        process = None
        reader = None
        slots = None
        stopped = False
        tail = []
        # Only changed, explicitly declared reports belong to this attempt.
        from .test_results import read_junit
        live_reports, json_reports = {}, {}
        for value in phase.artifacts:
            path = Path(value)
            kind = phase.artifact_types.get(value)
            if kind == 'junit':
                live_reports[path] = report_signature(path)
            elif kind == 'json':
                json_reports[path] = report_signature(path)
        live_cases = {}
        next_report_check = 0
        streaming_tests = False
        next_stream_snapshot = 0
        streamed_cases = {}
        file_states = {name: dict(name=name, status='planned') for name in phase.test_files}
        next_checkpoint = None

        def publish_progress(update, cases, *, files=False):
            nonlocal next_checkpoint
            row['live_tests'] = cases
            row['tests_provisional'] = True
            if files:
                row['test_files'] = list(file_states.values())
                update['test_files'] = row['test_files']
            update['live_tests'] = cases
            emit(update)
            if self.compact_events and next_checkpoint is None:
                next_checkpoint = time.monotonic() + CHECKPOINT_SECONDS

        def stream_progress(event):
            nonlocal streaming_tests, next_stream_snapshot
            streaming_tests = True
            kind = event.pop('kind')
            if (phase.infrastructure_recovery and kind.endswith('finished')
                    and event.get('status') in {'failed', 'error', 'crashed', 'timeout'}):
                # Final JUnit ingestion replaces live snapshots, but must not
                # erase a reported app/test failure and authorize automatic replay.
                failures = row.setdefault('observed_test_failures', [])
                if len(failures) < 100:
                    failures.append(dict(event, kind=kind))
            if kind.startswith('file_'):
                file_states[event['name']] = dict(event, status='running' if kind == 'file_started' else event['status'])
                if kind == 'file_started':
                    file_states[event['name']]['started_at'] = timestamp()
                elif (row.get('current_test') or {}).get('file') == event['name']:
                    row['current_test'] = None
            elif kind == 'test_started':
                row['current_test'] = dict(event, status='running', started_at=timestamp())
            else:
                identity = (event['file'], event['classname'], event['name'])
                streamed_cases[identity] = dict(event, suite=event['file'])
                row['current_test'] = None
            row['tests_provisional'] = True
            # Current-test transitions are immediate, but don't resend the
            # entire growing case inventory twice for every fast testcase.
            update = dict(type='phase', id=phase.id, status=row['status'],
                          current_test=row.get('current_test'), tests_provisional=True)
            if kind.startswith('file_') or time.monotonic() >= next_stream_snapshot:
                next_stream_snapshot = time.monotonic() + .25
                publish_progress(update, list(streamed_cases.values()), files=True)
            else:
                emit(update)

        def report_progress():
            nonlocal next_report_check
            if streaming_tests or time.monotonic() < next_report_check:
                return
            next_report_check = time.monotonic() + .5
            changed = False
            for path, previous in live_reports.items():
                try:
                    signature = report_signature(path)
                    if signature is None or signature == previous:
                        continue
                    cases = read_junit(path)
                except (OSError, ValueError):
                    # Writers may still be replacing a report. Final ingestion
                    # remains strict and decides the execution outcome.
                    continue
                live_reports[path] = signature
                live_cases[path] = sanitized_report(cases, report_redactor)
                changed = True
            if changed:
                publish_progress(dict(row, type='phase', tests_provisional=True),
                                 [case for cases in live_cases.values() for case in cases])

        try:
            process = launch_phase_process(phase, environment, launch)

            def read():
                try:
                    while chunk := process.stdout.readline(16384):
                        messages.put(chunk)
                finally:
                    messages.put(None)
            reader = Thread(target=read, daemon=True)
            reader.start()
            from .test_progress import parse_test_progress
            from .device_notice import parse_device_notice
            from . import step_slots
            with self.device_lock:
                release = self.handoffs.get(phase.id)
            # Only a step the executor handed its slots to may pause its timeout (step_slots).
            slots = step_slots.Tracker(release) if release is not None else None
            finished = False
            # Preserve the child's CRLF rather than translating it a second
            # time on Windows (which would produce CRCRLF/blank log lines).
            with (output / row['log']).open('w', encoding='utf-8', newline='') as stream:
                for line in setup:
                    stream.write(line + '\n')
                while not finished or process.poll() is None:
                    if not stopped and self.cancelled.is_set() and not phase.always:
                        row['status'] = 'cancelled'
                        stop_process(process, grace=phase.stop_grace)
                        stopped = True
                    elif not stopped and time.monotonic() - started - (slots.paused() if slots else 0) >= phase.timeout:
                        row['status'] = 'timeout'
                        stop_process(process, grace=phase.stop_grace)
                        stopped = True
                    load.poll()
                    report_progress()
                    if (next_checkpoint is not None and row['status'] == 'running'
                            and time.monotonic() >= next_checkpoint):
                        next_checkpoint = None
                        cases = list(streamed_cases.values()) if streaming_tests else row['live_tests']
                        checkpoint = dict(type='phase', id=phase.id, status='running', log=opening['log'],
                                          started_at=opening['started_at'], kind=phase.kind, required=phase.required,
                                          tests_provisional=True, current_test=row.get('current_test'),
                                          _test_inventory_checkpoint=True)
                        publish_progress(checkpoint, cases, files=streaming_tests)
                    if finished:
                        time.sleep(.05)
                        continue
                    try:
                        message = messages.get(timeout=.05)
                    except Empty:
                        continue
                    if message is None:
                        finished = True
                        continue
                    line = message.decode('utf-8', errors='replace')
                    # Redact field values after parsing. Filtering JSON text
                    # can eat its closing quote or miss escaped credentials.
                    progress = parse_test_progress(line)
                    if progress is not None:
                        stream_progress(sanitized_report(progress, report_redactor))
                        continue
                    notice = parse_device_notice(line)
                    if notice is not None:
                        self.device_notice(phase, row, {key: redact(value) if isinstance(value, str) else value
                                                        for key, value in notice.items()}, emit)
                        continue
                    marker = step_slots.parse(line) if slots is not None else None
                    if marker is not None:
                        self.step_slots_changed(phase, slots, marker, redact, emit)
                        continue
                    line = redact(line)
                    stream.write(line)
                    if messages.empty():
                        # Flush once per burst rather than per line; an idle
                        # child's output is still on disk immediately.
                        stream.flush()
                    tail = (tail + line.splitlines())[-6:]
                    emit(dict(type='output', phase=phase.id, text=line))
            reader.join(timeout=5)
            process.wait(timeout=5)
            row['exit_code'] = process.returncode
            if row['status'] == 'running':
                row['status'] = 'passed' if process.returncode == 0 else 'failed'
            if phase.artifacts and (row['status'] in {'passed', 'failed'}
                    or phase.infrastructure_recovery and row['status'] == 'timeout'):
                self._ingest_artifacts(phase, row, output, streamed_cases, json_reports, redact, report_redactor)
        except OperationCancelled as error:
            row.update(status='cancelled', error=redact(str(error)))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            row.update(status='failed', error=redact(str(error)))
        finally:
            if process is not None:
                try:
                    if not stopped:
                        stop_process(process, grace=phase.stop_grace)
                    row['process_cleanup'] = 'completed'
                except (OSError, subprocess.SubprocessError) as error:
                    row.update(status='failed', process_cleanup='failed', cleanup_error=redact(str(error)))
                # Never block closing a pipe while its reader still holds it.
                # A persistent OS cleanup error remains an explicit failed phase.
                if reader is None or not reader.is_alive():
                    process.stdout.close()
                if os.name == 'nt':
                    process.close()
        for info in file_states.values():
            if info.get('status') == 'running':
                info['status'] = row['status'] if row['status'] != 'passed' else 'reported'
        if streaming_tests:
            row['test_files'] = list(file_states.values())
            if row.get('tests_provisional'):
                row['live_tests'] = list(streamed_cases.values())
        row.update(seconds=time.monotonic() - started, finished_at=timestamp(), current_test=None)
        if slots is not None:
            slots.record(row)
        from . import host_load
        if host := load.record():
            row['host_load'] = host
            if row['status'] == 'timeout' and host_load.starved(host):
                row['starved'] = True
                row.setdefault('error', f'Timed out after {phase.timeout:g} s while the host was overloaded '
                                        f'({host_load.describe(host)}): most likely starved of CPU, not stuck.')
        if row['status'] != 'passed':
            row['summary'] = '\n'.join(tail)
        return row
