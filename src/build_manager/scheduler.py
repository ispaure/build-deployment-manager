# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Host-wide work classes: how many heavy jobs of each kind may run at once, across every project.

A class is a host resource named ``class:<name>`` in the Manager's resource slots, so runs and
ad-hoc jobs started with ``build-manager slot`` share one queue. Slots are operating-system file
locks: a killed job frees its slot without a heartbeat. The machine's capacities live in
``resources/scheduler.json`` in the Manager's configuration folder; without it, defaults sized
from the core count apply.
"""
import os
from pathlib import Path
import subprocess
import sys
from threading import Event

from .profiles import load_profile, save_profile
from .resources import ELASTIC, HostResourceSlots

# compile: builds that use every core; metal-check: GPU-bound checks with one busy thread;
# test: test and validation suites, which use several cores; simulator and device: jobs on one
# simulator or device (leases still pick which); io: light work.
CLASSES = ('compile', 'metal-check', 'test', 'simulator', 'device', 'io')
SETTINGS = 'scheduler.json'
SLOT_ENVIRONMENT = 'BUILD_MANAGER_SLOT_CLASS'
# Every class this process or an ancestor holds, comma-separated: a nested request for one of
# them reuses the ancestor's slot instead of waiting on it, which could deadlock.
HELD_ENVIRONMENT = 'BUILD_MANAGER_SLOT_HELD'


def held(environment=None):
    value = (os.environ if environment is None else environment).get(HELD_ENVIRONMENT, '')
    return {name for name in value.split(',') if name in CLASSES}


def holding(name, environment=None):
    """The variables a command run inside a ``name`` slot gets."""
    return {SLOT_ENVIRONMENT: name, HELD_ENVIRONMENT: ','.join(sorted(held(environment) | {name}))}


# What a step's command says about its class when neither the step nor the project names one.
COMPILERS = frozenset({'xcodebuild', 'ninja', 'make', 'gmake', 'cargo', 'gradle', 'gradlew', 'msbuild', 'swift'})
# Test runners: a command, or a Python module run with -m.
TEST_COMMANDS = frozenset({'pytest', 'py.test', 'tox', 'nox'})
TEST_MODULES = frozenset({'pytest', 'unittest', 'build_manager.contracts'})


def inferred_class(argv):
    """The class a command most likely needs, or '' when it does not say."""
    name = Path(argv[0]).name.lower().removesuffix('.exe') if argv else ''
    second = argv[1] if len(argv) > 1 else ''
    if name == 'xcrun':
        name, second = (Path(second).name.lower(), argv[2] if len(argv) > 2 else '')
    if name == 'simctl':
        return 'simulator'
    if name in {'devicectl', 'ios-deploy'} or name == 'adb' and second in {'install', 'install-multiple'}:
        return 'device'
    if name == 'cmake' and second == '--build' or name in COMPILERS - {'swift'} or name == 'swift' and second == 'build':
        return 'compile'
    if name in TEST_COMMANDS or name == 'swift' and second == 'test':
        return 'test'
    if name.startswith('python') and '-m' in argv[1:-1] and argv[argv.index('-m', 1) + 1] in TEST_MODULES:
        return 'test'
    return ''


def phase_class(phase):
    """The class ``phase`` queues in: its own, else one its command implies, else test for a step
    that declares itself a test (effect test); '' for none. A cleanup step never queues: it frees
    what its run still holds, such as a simulator, so it can't wait behind another run's work."""
    if phase.work_class == 'none' or phase.kind == 'cleanup':
        return ''
    return phase.work_class or inferred_class(phase.argv) or ('test' if phase.effect == 'test' else '')


def validate_patterns(value):
    """A descriptor's work_classes: {step ID pattern: class or none}."""
    if (not isinstance(value, dict) or any(not isinstance(key, str) or not key for key in value)
            or any(item not in (*CLASSES, 'none') for item in value.values())):
        raise ValueError('work_classes maps step ID patterns to ' + ', '.join(CLASSES) + ' or none.')
    return value


# The Manager's step ID conventions, for steps that are scripts: first match wins, so a UI test
# (ui-*) queues for a simulator and a device test for a device before the test patterns apply.
DEFAULT_PATTERNS = (
    ('build-*', 'compile'), ('*-build', 'compile'), ('compile-*', 'compile'),
    ('upload-*', 'io'), ('firebase-*', 'io'), ('sign-*', 'io'), ('package-*', 'io'), ('verify-*', 'io'),
    ('*simulator*', 'simulator'), ('*-sim-*', 'simulator'), ('ui-*', 'simulator'),
    ('install-*', 'device'), ('ready-*', 'device'), ('*device*', 'device'),
    ('test', 'test'), ('tests', 'test'), ('test-*', 'test'), ('tests-*', 'test'), ('*-test', 'test'),
    ('*-tests', 'test'), ('unit-*', 'test'), ('validate', 'test'), ('validate-*', 'test'),
    ('validation', 'test'), ('*-validation', 'test'), ('lint', 'test'), ('lint-*', 'test'), ('*-lint', 'test'),
)


def default_class(step):
    from fnmatch import fnmatchcase
    return next((value for key, value in DEFAULT_PATTERNS if fnmatchcase(step, key)), '')


def classify(plan, patterns=None):
    """Class each step the adapter left unclassed: the project's patterns, then the Manager's.

    Return (plan, sources): sources maps each step classed here to 'project' or 'default'.
    """
    from dataclasses import replace
    from fnmatch import fnmatchcase
    phases, sources = [], {}
    for phase in plan.phases:
        if not phase.work_class:
            match = next((value for key, value in (patterns or {}).items() if fnmatchcase(phase.id, key)), '')
            source = 'project' if match else ''
            if not match and (match := default_class(phase.id)):
                source = 'default'
            if match:
                phase = replace(phase, work_class=match)
                sources[phase.id] = source
        phases.append(phase)
    return replace(plan, phases=tuple(phases)), sources


def explain(plan):
    """Each step's class and where it came from: adapter, project, default, command or none."""
    sources = plan.adapter.get('work_class_sources', {}) if isinstance(plan.adapter, dict) else {}
    rows = []
    for phase in plan.phases:
        work_class = phase_class(phase)
        if phase.id in sources:
            source = sources[phase.id]
        elif phase.work_class:
            source = 'adapter'
        elif work_class and not inferred_class(phase.argv):
            source = 'effect'
        else:
            source = 'command' if work_class else 'none'
        rows.append(dict(step=phase.id, work_class=work_class or 'none', source=source))
    return rows


def default_capacities(cores=None):
    cores = cores or os.cpu_count() or 2
    # A GPU check keeps about one core busy, so more fit than builds; load still cuts them to one.
    return {'compile': 2 if cores >= 16 else 1, 'metal-check': max(2, min(4, cores // 4)), 'test': max(2, min(8, cores // 4)),
            'simulator': 2, 'device': 2, 'io': max(2, min(8, cores // 4))}


def settings_path(directory=None):
    return HostResourceSlots(directory).directory / SETTINGS


# Load-aware admission for the heavy classes. Busy starts at busy_load_per_core and ends only once
# the load falls to calm_load_per_core, so admission does not flap; while busy, a heavy class
# admits one job. At or under quiet_load_per_core it admits quiet_extra more than its capacity.
# A step that starts while busy also caps its own parallel tools at busy_jobs (0: a quarter of the
# cores, at least two); see parallelism. min_free_gb is the free-space floor before a command
# project captures its source (0: off); see disk_guard.
DEFAULT_ADMISSION = dict(heavy=['compile', 'metal-check', 'test'], busy_load_per_core=1.25, calm_load_per_core=0.75,
                         quiet_load_per_core=0.35, quiet_extra=1, memory_pressure=True, busy_jobs=0, min_free_gb=100)
STATE = 'scheduler-state.json'
SAMPLE_SECONDS = 5.0


def validate(values):
    if not isinstance(values, dict) or set(values) - {'capacities', 'admission', 'reaper', 'queue'}:
        raise ValueError('scheduler.json holds only "capacities", "admission", "reaper" and "queue".')
    from .work_queue import validate as validate_queue
    validate_queue(values.get('queue', {}))
    from .idle_reaper import validate as validate_reaper
    validate_reaper(values.get('reaper', {}))
    capacities = values.get('capacities', {})
    if (not isinstance(capacities, dict) or set(capacities) - set(CLASSES)
            or any(type(value) is not int or not 1 <= value <= 64 for value in capacities.values())):
        raise ValueError('Scheduler capacities are whole numbers 1–64 for the classes ' + ', '.join(CLASSES) + '.')
    admission = values.get('admission', {})
    if not isinstance(admission, dict) or set(admission) - set(DEFAULT_ADMISSION):
        raise ValueError('Scheduler admission keys are ' + ', '.join(DEFAULT_ADMISSION) + '.')
    merged = {**DEFAULT_ADMISSION, **admission}
    loads = [merged[key] for key in ('quiet_load_per_core', 'calm_load_per_core', 'busy_load_per_core')]
    if (not isinstance(merged['heavy'], list) or not set(merged['heavy']) <= set(CLASSES)
            or any(type(value) not in (int, float) or not 0 < value <= 64 for value in loads)
            or not loads[0] <= loads[1] < loads[2]
            or type(merged['quiet_extra']) is not int or not 0 <= merged['quiet_extra'] <= 16
            or type(merged['memory_pressure']) is not bool
            or type(merged['busy_jobs']) is not int or not 0 <= merged['busy_jobs'] <= 64
            or type(merged['min_free_gb']) not in (int, float) or not 0 <= merged['min_free_gb'] <= 100000):
        raise ValueError('Scheduler admission needs heavy classes, loads per core with quiet <= calm < busy, '
                         'quiet_extra 0–16, memory_pressure true or false, busy_jobs 0–64 and min_free_gb 0–100000.')
    return values


def machine_settings(directory=None):
    """The machine's class capacities and admission rules: saved values over the defaults."""
    saved = validate(load_profile(settings_path(directory)) or {})
    from .idle_reaper import DEFAULTS as REAPER
    from .work_queue import DEFAULTS as QUEUE
    return dict(capacities={**default_capacities(), **saved.get('capacities', {})},
                admission={**DEFAULT_ADMISSION, **saved.get('admission', {})},
                reaper={**REAPER, **saved.get('reaper', {})},
                queue={**QUEUE, **saved.get('queue', {})})


def configure(capacities=None, directory=None, *, admission=None, reaper=None, queue=None):
    """Save capacities, admission or reaper rules for some keys; the others keep their saved or default values."""
    path = settings_path(directory)
    saved = load_profile(path) or {}
    values = dict(capacities={**saved.get('capacities', {}), **dict(capacities or {})},
                  admission={**saved.get('admission', {}), **dict(admission or {})},
                  reaper={**saved.get('reaper', {}), **dict(reaper or {})},
                  queue={**saved.get('queue', {}), **dict(queue or {})})
    validate(values)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_profile(path, values, allowed={'capacities', 'admission', 'reaper', 'queue'})
    return machine_settings(directory)


def resource(name):
    if name not in CLASSES:
        raise ValueError(f'Unknown work class {name!r}; use one of ' + ', '.join(CLASSES) + '.')
    return ELASTIC + name


def requirement(name, directory=None):
    """The (requirements, capacities) a job of class ``name`` acquires: the most it may ever hold."""
    settings = machine_settings(directory)
    ceiling = settings['capacities'][name]
    if name in settings['admission']['heavy']:
        ceiling = min(64, ceiling + settings['admission']['quiet_extra'])
    key = resource(name)
    return {key: 1}, {key: ceiling}


def memory_pressure():
    """macOS's memory pressure level: 1 normal, 2 warning, 4 critical; 0 where it is unknown."""
    if sys.platform != 'darwin':
        return 0
    try:
        found = subprocess.run(['sysctl', '-n', 'kern.memorystatus_vm_pressure_level'], capture_output=True,
                               text=True, timeout=5)
        return int(found.stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def host_state(directory=None, *, load=None, pressure=memory_pressure, clock=None):
    """``{mode, load_per_core, pressure}``: mode is busy, normal or quiet, with busy's hysteresis.

    Samples at most every SAMPLE_SECONDS; the state is shared by every process through
    ``scheduler-state.json``, so each sees the same mode. Call under the configuration lock.
    """
    import time
    from . import host_load
    clock = clock or time.time
    path = HostResourceSlots(directory).directory / STATE
    saved = load_profile(path) or {}
    now = clock()
    if saved.get('sampled', 0) + SAMPLE_SECONDS > now >= saved.get('sampled', 0):
        return dict(mode=saved['mode'], load_per_core=saved['load_per_core'], pressure=saved['pressure'])
    rules = machine_settings(directory)['admission']
    value = (load or host_load.load)()
    per_core = round(value / host_load.cores(), 2) if value is not None else 0.0
    level = pressure() if rules['memory_pressure'] else 0
    was_busy = saved.get('mode') == 'busy'
    if per_core >= rules['busy_load_per_core'] or level >= 2 or was_busy and per_core > rules['calm_load_per_core']:
        mode = 'busy'
    elif per_core <= rules['quiet_load_per_core']:
        mode = 'quiet'
    else:
        mode = 'normal'
    path.parent.mkdir(parents=True, exist_ok=True)
    save_profile(path, dict(mode=mode, load_per_core=per_core, pressure=level, sampled=now),
                 allowed={'mode', 'load_per_core', 'pressure', 'sampled'})
    return dict(mode=mode, load_per_core=per_core, pressure=level)


def ticket(directory=None, *, project='', priority=None, work_limits=None, label=''):
    """A place in the host-wide line for the work classes (see work_queue).

    ``work_limits`` are the project's own lower limits per class; a slot job a step starts
    inherits its step's from BUILD_MANAGER_WORK_LIMITS.
    """
    import json
    import os
    from .resources import HostResourceSlots
    from .work_queue import LIMITS_ENVIRONMENT, PRIORITY_ENVIRONMENT, Ticket, validate_limits
    from .simulator_ledger import PROJECT_ENVIRONMENT
    if work_limits is None:
        try:
            work_limits = validate_limits(json.loads(os.environ.get(LIMITS_ENVIRONMENT) or '{}'))
        except ValueError:
            work_limits = {}
    return Ticket(HostResourceSlots(directory).directory, rules=machine_settings(directory)['queue'],
                  project=project or os.environ.get(PROJECT_ENVIRONMENT, ''),
                  priority=priority or os.environ.get(PRIORITY_ENVIRONMENT) or 'normal',
                  applies=lambda name: name.startswith(ELASTIC),
                  limits={resource(name): value for name, value in work_limits.items()}, label=label)


def limits(directory=None, **sampling):
    """For HostResourceSlots.acquire: how many slots of a heavy class may be held right now."""
    def allowed(name):
        if not name.startswith(ELASTIC):
            return None
        work_class = name[len(ELASTIC):]
        settings = machine_settings(directory)
        if work_class not in settings['admission']['heavy']:
            return None
        return allowed_in(settings, work_class, host_state(directory, **sampling)['mode'])
    return allowed


def allowed_in(settings, work_class, mode):
    """How many slots of ``work_class`` admission allows while the host is in ``mode``."""
    base = settings['capacities'][work_class]
    if work_class not in settings['admission']['heavy']:
        return base
    return 1 if mode == 'busy' else base + settings['admission']['quiet_extra'] if mode == 'quiet' else base


def queue_snapshot(directory=None):
    """A lock-free read of the host-wide line, for display: every waiting ticket with its place,
    the host's last sampled mode, and each class's capacity and the slots that mode allows.
    It never samples the host, takes a lock or changes the line."""
    from . import work_queue
    from .profiles import load_profile
    settings = machine_settings(directory)
    try:
        mode = str((load_profile(HostResourceSlots(directory).directory / STATE) or {}).get('mode') or '')
    except ValueError:
        mode = ''
    return dict(mode=mode, capacities=dict(settings['capacities']),
                allowed={name: allowed_in(settings, name, mode) for name in CLASSES},
                tickets=work_queue.waiting(directory))


JOBS_ENVIRONMENT = 'BUILD_MANAGER_JOBS'
# How many parallel jobs each tool may start, read from the environment. Numbers only go down.
JOB_VARIABLES = ('CMAKE_BUILD_PARALLEL_LEVEL', 'CARGO_BUILD_JOBS', 'PYTEST_XDIST_AUTO_NUM_WORKERS')
XCODEBUILD_ACTIONS = frozenset({'build', 'archive', 'test', 'build-for-testing', 'test-without-building',
                                'analyze', 'installsrc', 'install'})


def busy_jobs(directory=None, cores=None):
    """How many parallel jobs one step may start while the host is busy."""
    from . import host_load
    configured = machine_settings(directory)['admission']['busy_jobs']
    return configured or max(2, (cores or host_load.cores()) // 4)


def _lower(value, cap):
    try:
        return str(min(int(value), cap))
    except (TypeError, ValueError):
        return str(cap)


STATE_LIFETIME = 60.0


def current_mode(directory=None, clock=None):
    """The host's busy, normal or quiet mode from the shared reading; sampled again only when it is
    over a minute old. Parallel steps read it without contending for the configuration lock."""
    import time
    from .locking import WorkspaceBusy, workspace_lock
    now = (clock or time.time)()
    slots = HostResourceSlots(directory)
    saved = {}
    try:
        saved = load_profile(slots.directory / STATE) or {}
        if saved.get('mode') in ('busy', 'normal', 'quiet') and 0 <= now - saved.get('sampled', 0) <= STATE_LIFETIME:
            return saved['mode']
        if not slots.directory.is_dir():
            # Nothing has used this resource folder yet; a step with no slots never creates it.
            return 'normal'
        with workspace_lock(slots.directory / 'configuration.lock', timeout=10):
            return host_state(directory)['mode']
    except (OSError, ValueError, WorkspaceBusy):
        return saved.get('mode') or 'normal'


def parallelism(phase, directory=None, *, mode=None):
    """``(phase, jobs)``: the step with its in-step parallelism capped while the host is busy.

    Every step gets ``BUILD_MANAGER_JOBS``: the cores, or the busy cap. While busy, the common
    tools' own settings are lowered to the cap too (CMake, Cargo, pytest-xdist's ``-n auto``,
    Make's ``-j``, Gradle's workers), and a direct ``xcodebuild`` build or test gets ``-jobs``
    unless it names its own. A value the step already set is kept when it is lower. ``jobs`` is
    the cap applied, or 0 when the host is not busy.
    """
    from dataclasses import replace
    from . import host_load
    if mode is None:
        mode = current_mode(directory)
    environment = dict(phase.environment)
    if mode != 'busy':
        environment.setdefault(JOBS_ENVIRONMENT, str(host_load.cores()))
        return replace(phase, environment=environment), 0
    cap = busy_jobs(directory)
    inherited = {**os.environ, **environment}
    environment[JOBS_ENVIRONMENT] = _lower(inherited.get(JOBS_ENVIRONMENT, cap), cap)
    for name in JOB_VARIABLES:
        environment[name] = _lower(inherited.get(name, cap), cap)
    make = inherited.get('MAKEFLAGS', '')
    if not any(flag.startswith(('-j', '--jobs')) for flag in make.split()):
        environment['MAKEFLAGS'] = f'{make} -j{cap}'.strip()
    gradle = inherited.get('GRADLE_OPTS', '')
    if 'org.gradle.workers.max' not in gradle:
        environment['GRADLE_OPTS'] = f'{gradle} -Dorg.gradle.workers.max={cap}'.strip()
    argv = tuple(phase.argv)
    if (argv and Path(argv[0]).name == 'xcodebuild' and '-jobs' not in argv
            and any(argument in XCODEBUILD_ACTIONS for argument in argv[1:])):
        argv = (argv[0], '-jobs', str(cap), *argv[1:])
    return replace(phase, argv=argv, environment=environment), cap


def slot(name, command=(), *, wait=None, hold=False, directory=None, stdin=None, stdout=None,
         message=lambda text: print(text, file=sys.stderr, flush=True), project='', priority=None):
    """Run ``command`` while holding one slot of class ``name``; return its result.

    ``wait`` is the most seconds to queue (None waits until a slot frees). With ``hold`` and no
    command, one JSON line is written once the slot is held, and the slot is kept until
    ``stdin`` reaches end of file, so a script that keeps the pipe open holds it.
    """
    import json
    from .idle_reaper import in_background
    in_background(directory)
    command = list(command)
    if command[:1] == ['--']:
        command = command[1:]
    if hold and command:
        raise ValueError('Either hold the slot or name a command, not both.')
    if not command and not hold:
        raise ValueError('Name the command to run in the slot after --, or pass --hold.')
    if wait is not None and not wait >= 0:
        raise ValueError('Wait at least 0 seconds for a slot.')
    requirements, capacities = requirement(name, directory)
    if name in held():
        # Already inside a slot of this class (a run or step started from a held slot): use it.
        requirements = {}
    slots = HostResourceSlots(directory)
    capacity = capacities[resource(name)]

    def queued(value):
        if value.get('type') == 'waiting':
            reason = value.get('reason', '')
            detail = reason[reason.index('(') + 1:-1] if '(' in reason else f'all {capacity} are in use'
            message(f'Waiting for a {name} slot: {detail}.')
    try:
        with slots.acquire(requirements, capacities, cancelled=Event(), timeout=wait, event=queued,
                           limits=limits(directory), ticket=ticket(directory, project=project, priority=priority,
                                                                    label=' '.join(command)[:120] or 'held slot')):
            if hold:
                output = stdout or sys.stdout
                output.write(json.dumps(dict(work_class=name, capacity=capacity, held=True)) + '\n')
                output.flush()
                for _ in stdin or sys.stdin:  # Anything written is ignored; end of file releases.
                    pass
                code = 0
            else:
                from .models import Phase
                # The same in-step caps as a run's steps while the host is busy.
                capped, _ = parallelism(Phase(name, tuple(command), os.getcwd()), directory)
                code = subprocess.run(list(capped.argv), env={**os.environ, **capped.environment, **holding(name)},
                                      check=False).returncode
    except RuntimeError as error:
        if 'timed out' not in str(error):
            raise
        return dict(status='busy', work_class=name, capacity=capacity,
                    message=f'No {name} slot freed within {wait:g} s; all {capacity} stayed in use.')
    return dict(status='passed' if code == 0 else 'failed', exit_code=code, work_class=name, capacity=capacity)


def overview(directory=None, *, devices=True):
    """What ``build-manager queue`` shows: the host's state, each class's slots and line, the steps
    waiting outside this Mac with no slot (idle_steps), and booted devices."""
    import hashlib
    from contextlib import ExitStack
    from .locking import workspace_lock
    from .profiles import load_profile
    from . import work_queue
    slots = HostResourceSlots(directory)
    settings = machine_settings(directory)
    allowed = limits(directory)
    classes = []
    slots.directory.mkdir(parents=True, exist_ok=True)
    with workspace_lock(slots.directory / 'configuration.lock'):
        state = host_state(directory)
        for name in CLASSES:
            ceiling = requirement(name, directory)[1][resource(name)]
            key = hashlib.sha256(resource(name).encode()).hexdigest()
            running = []
            for slot in range(ceiling):
                try:
                    with ExitStack() as probe:
                        probe.enter_context(workspace_lock(slots.directory / f'{key}.{slot}.lock'))
                except RuntimeError:
                    holder = load_profile(slots.directory / f'{key}.{slot}.holder.json') or {}
                    running.append(dict(slot=slot, project=holder.get('project') or 'unknown'))
            limit = allowed(resource(name))
            classes.append(dict(name=name, capacity=settings['capacities'][name],
                                allowed_now=settings['capacities'][name] if limit is None else limit,
                                running=running))
    waiting = work_queue.waiting(directory)
    for row in classes:
        row['waiting'] = [dict(project=ticket['project'], priority=ticket['priority'], step=ticket['step'],
                               position=ticket['position'], reason=ticket['reason'],
                               waited_seconds=ticket['waited_seconds']) for ticket in waiting
                          if ticket['class'] == row['name']]
    from .step_slots import idle_steps
    # Steps waiting on a device or App Store Connect: they hold no slot and add no load.
    result = dict(host=state, classes=classes, idle_steps=idle_steps(directory))
    if devices:
        from .idle_reaper import reap
        found = reap(directory, look_only=True)
        result['simulators'] = sorted(found['kept'] + [dict(row, reason='due: ' + row['reason'])
                                                       for row in found['shutdown']], key=lambda row: row['name'])
        vms = found.get('vms') or {}
        result['vms'] = sorted(vms.get('kept', []) + [dict(row, reason='due: ' + row['reason'])
                                                      for row in vms.get('shutdown', [])], key=lambda row: row['vm'])
    return result
