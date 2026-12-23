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
# simulator and device: jobs on one simulator or device (leases still pick which); io: light work.
CLASSES = ('compile', 'metal-check', 'simulator', 'device', 'io')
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
    return ''


def phase_class(phase):
    """The class ``phase`` queues in: its own, else one its command implies; '' for none."""
    if phase.work_class == 'none':
        return ''
    return phase.work_class or inferred_class(phase.argv)


def validate_patterns(value):
    """A descriptor's work_classes: {step ID pattern: class or none}."""
    if (not isinstance(value, dict) or any(not isinstance(key, str) or not key for key in value)
            or any(item not in (*CLASSES, 'none') for item in value.values())):
        raise ValueError('work_classes maps step ID patterns to ' + ', '.join(CLASSES) + ' or none.')
    return value


def classify(plan, patterns):
    """``plan`` with each step the adapter left unclassed given the first matching pattern's class."""
    from dataclasses import replace
    from fnmatch import fnmatchcase
    if not patterns:
        return plan
    phases = []
    for phase in plan.phases:
        if not phase.work_class:
            match = next((value for key, value in patterns.items() if fnmatchcase(phase.id, key)), '')
            phase = replace(phase, work_class=match) if match else phase
        phases.append(phase)
    return replace(plan, phases=tuple(phases))


def default_capacities(cores=None):
    cores = cores or os.cpu_count() or 2
    return {'compile': 2 if cores >= 16 else 1, 'metal-check': 2, 'simulator': 2, 'device': 1,
            'io': max(2, min(8, cores // 4))}


def settings_path(directory=None):
    return HostResourceSlots(directory).directory / SETTINGS


def validate(values):
    if not isinstance(values, dict) or set(values) - {'capacities'}:
        raise ValueError('scheduler.json holds only "capacities".')
    capacities = values.get('capacities', {})
    if (not isinstance(capacities, dict) or set(capacities) - set(CLASSES)
            or any(type(value) is not int or not 1 <= value <= 64 for value in capacities.values())):
        raise ValueError('Scheduler capacities are whole numbers 1–64 for the classes ' + ', '.join(CLASSES) + '.')
    return values


def machine_settings(directory=None):
    """The machine's class capacities: the saved ones over the defaults for this core count."""
    saved = validate(load_profile(settings_path(directory)) or {})
    return dict(capacities={**default_capacities(), **saved.get('capacities', {})})


def configure(capacities, directory=None):
    """Save capacities for some classes; the others keep their defaults."""
    values = validate(dict(capacities=dict(capacities)))
    path = settings_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_profile(path, values, allowed={'capacities'})
    return machine_settings(directory)


def resource(name):
    if name not in CLASSES:
        raise ValueError(f'Unknown work class {name!r}; use one of ' + ', '.join(CLASSES) + '.')
    return ELASTIC + name


def requirement(name, directory=None):
    """The (requirements, capacities) a job of class ``name`` acquires from HostResourceSlots."""
    key = resource(name)
    return {key: 1}, {key: machine_settings(directory)['capacities'][name]}


def slot(name, command=(), *, wait=None, hold=False, directory=None, stdin=None, stdout=None,
         message=lambda text: print(text, file=sys.stderr, flush=True)):
    """Run ``command`` while holding one slot of class ``name``; return its result.

    ``wait`` is the most seconds to queue (None waits until a slot frees). With ``hold`` and no
    command, one JSON line is written once the slot is held, and the slot is kept until
    ``stdin`` reaches end of file, so a script that keeps the pipe open holds it.
    """
    import json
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
            message(f'Waiting for a {name} slot: all {capacity} are in use.')
    try:
        with slots.acquire(requirements, capacities, cancelled=Event(), timeout=wait, event=queued):
            if hold:
                output = stdout or sys.stdout
                output.write(json.dumps(dict(work_class=name, capacity=capacity, held=True)) + '\n')
                output.flush()
                for _ in stdin or sys.stdin:  # Anything written is ignored; end of file releases.
                    pass
                code = 0
            else:
                code = subprocess.run(command, env=dict(os.environ, **holding(name)), check=False).returncode
    except RuntimeError as error:
        if 'timed out' not in str(error):
            raise
        return dict(status='busy', work_class=name, capacity=capacity,
                    message=f'No {name} slot freed within {wait:g} s; all {capacity} stayed in use.')
    return dict(status='passed' if code == 0 else 'failed', exit_code=code, work_class=name, capacity=capacity)
