# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Opt-in Manager test route: build-tests.json suites as Test plans and build gates.

A project declares ``test_route`` in build-project.json. The Manager then
captures the declared source, turns the build-tests.json group into phases with
``build_test_phases``, binds fresh JUnit/JSON report paths, and either serves the
route operation itself or puts the same phases ahead of chosen build operations.
Project tests are never imported here: phases run the project's runner, and the
optional checker inventory runs in the project's own interpreter.
"""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
from uuid import uuid4

from .identifiers import is_identifier as _identifier
from .models import Plan

KEY = 'test_route'
MANAGER = '@manager'
FIELDS = {'group', 'runner', 'report_args', 'interpreters', 'environment', 'inventory',
          'source', 'platforms', 'operation', 'before', 'journeys', 'max_workers', 'skipped_tests', 'expected_skips',
          'include_ignored'}
INVENTORY_LIMIT = 16 * 1024 * 1024
MANAGER_SOURCE = Path(__file__).resolve().parents[1]


def _arguments(value, field, *, empty=False):
    if (not isinstance(value, list) or (not value and not empty)
            or any(not isinstance(arg, str) or not arg or '\x00' in arg for arg in value)):
        raise ValueError(f'test_route.{field} must be a list of nonempty arguments.')
    return list(value)


def _interpreter_path(value, field):
    if value == MANAGER:
        return value
    from .command_project import relative
    rest = value[len('{project}/'):] if isinstance(value, str) and value.startswith('{project}/') else value
    try:
        relative(rest)
    except ValueError:
        raise ValueError(f'{field} must be {MANAGER}, a checkout-relative path or {{project}}/<path>; '
                         'the route never searches PATH.') from None
    return value


def validate(descriptor, capabilities, *, command_operations=None):
    """Return the normalized route, or None when the descriptor does not opt in."""
    if KEY not in descriptor:
        return None
    route = descriptor[KEY]
    if not isinstance(route, dict) or set(route) - FIELDS:
        raise ValueError('test_route supports only: ' + ', '.join(sorted(FIELDS)) + '.')
    if not _identifier(route.get('group')):
        raise ValueError('test_route.group must name a build-tests.json group.')
    runner = _arguments(route.get('runner'), 'runner')
    if runner.count('{directory}') != 1:
        raise ValueError('test_route.runner needs exactly one {directory} argument.')
    report = _arguments(route.get('report_args'), 'report_args')
    if report.count('{junit}') != 1 or report.count('{json}') > 1 or '{directory}' in report:
        raise ValueError('test_route.report_args needs exactly one {junit}, at most one {json}, and no {directory}.')
    interpreters = route.get('interpreters')
    if not isinstance(interpreters, dict) or not interpreters:
        raise ValueError('test_route.interpreters must map build-tests.json interpreter names to executables.')
    normalized = {}
    for name, value in interpreters.items():
        field = 'test_route.interpreters.' + str(name)
        if not _identifier(name):
            raise ValueError(field + ' must be a stable interpreter name.')
        if isinstance(value, dict):
            if not value or any(host not in {'darwin', 'linux', 'win32'} for host in value):
                raise ValueError(field + ' host mappings need darwin, linux or win32 keys.')
            normalized[name] = {host: _interpreter_path(path, field) for host, path in value.items()}
        else:
            normalized[name] = _interpreter_path(value, field)
    environment = route.get('environment', {})
    if (not isinstance(environment, dict) or any(not isinstance(k, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k)
            or not isinstance(v, str) or '\x00' in v for k, v in environment.items())):
        raise ValueError('test_route.environment must map variable names to text values.')
    from .credentials import reject_secrets
    reject_secrets(environment)
    inventory = route.get('inventory')
    if inventory is not None:
        if (not isinstance(inventory, dict) or set(inventory) - {'command', 'interpreter', 'paths'}
                or inventory.get('interpreter') not in normalized
                or inventory.get('paths', 'suite') not in {'suite', 'checkout'}):
            raise ValueError('test_route.inventory needs a command, a declared interpreter and paths suite|checkout.')
        inventory = dict(command=_arguments(inventory.get('command'), 'inventory.command'),
                         interpreter=inventory['interpreter'], paths=inventory.get('paths', 'suite'))
    source = route.get('source')
    if source is None and command_operations is None:
        raise ValueError('test_route.source must list the checkout files and folders the tests need.')
    if source is not None:
        from .command_project import relative
        for name in _arguments(source, 'source'):
            relative(name)
            if name == '.' or any(p in {'.git', '.venv', 'test-results', '__pycache__'} for p in PurePosixPath(name).parts):
                raise ValueError('test_route.source must select public source, excluding environments and generated outputs.')
        source = list(source)
    platforms = route.get('platforms', ['host'])
    if (not isinstance(platforms, list) or not platforms or len(set(platforms)) != len(platforms)
            or any(target not in capabilities['platforms'] for target in platforms)):
        raise ValueError('test_route.platforms must list declared platforms.')
    operation = route.get('operation', 'Test')
    if not isinstance(operation, str) or not operation.strip():
        raise ValueError('test_route.operation must name the Test operation.')
    if command_operations is not None:
        if operation in command_operations:
            raise ValueError('test_route serves operation ' + repr(operation) +
                             '; remove that command operation or name another route operation.')
        known = list(command_operations)
    else:
        from .adapter_sdk import operations_for
        if any(operation not in operations_for(dict(capabilities=capabilities), target) for target in platforms):
            raise ValueError('test_route.operation must be declared for every route platform.')
        known = capabilities['operations']
    before = route.get('before', [])
    if (not isinstance(before, list) or len(set(before)) != len(before)
            or any(name not in known or name == operation for name in before)):
        raise ValueError('test_route.before must list declared build operations other than the route operation.')
    max_workers = route.get('max_workers', 1)
    if type(max_workers) is not int or not 1 <= max_workers <= 16:
        raise ValueError('test_route.max_workers must be 1–16.')
    skipped = route.get('skipped_tests', 'allow')
    if skipped not in ('allow', 'fail'):
        raise ValueError('test_route.skipped_tests must be allow or fail.')
    expected = route.get('expected_skips', [])
    from .models import validate_expected_skips
    try:
        validate_expected_skips(expected, skipped)
    except ValueError as error:
        raise ValueError('test_route.expected_skips: ' + str(error)) from None
    if type(route.get('include_ignored', False)) is not bool:
        raise ValueError('test_route.include_ignored must be true or false.')
    journeys = route.get('journeys', False)
    if type(journeys) is not bool or journeys and (command_operations is not None or not descriptor.get('journey')):
        raise ValueError('test_route.journeys needs a declared journey capability and must be true or false.')
    return dict(group=route['group'], runner=runner, report_args=report, interpreters=normalized,
                environment=dict(environment), inventory=inventory, source=source, platforms=list(platforms),
                operation=operation, before=list(before), journeys=journeys, max_workers=max_workers,
                skipped_tests=skipped, expected_skips=list(expected),
                include_ignored=route.get('include_ignored', False))


def route_of(descriptor):
    return descriptor.get(KEY)


def serves(descriptor, operation, target):
    route = route_of(descriptor)
    return bool(route) and operation == route['operation'] and target in route['platforms']


def gates(descriptor, operation):
    route = route_of(descriptor)
    return bool(route) and operation in route['before']


def manager_python():
    """The Manager's own interpreter, or None in a frozen application."""
    python = sys.executable or ''
    if getattr(sys, 'frozen', False) or not Path(python).is_absolute() or not Path(python).is_file():
        return None
    return python


def _expand(text, values):
    for token, value in values.items():
        text = text.replace(token, value)
    return text


def _declared(route, name):
    value = route['interpreters'].get(name)
    return value.get(sys.platform) if isinstance(value, dict) else value


def _interpreters(route, root, needed):
    result = {}
    for name in needed:
        value = _declared(route, name)
        if value is None:
            raise ValueError(f'test_route.interpreters has no {name!r} interpreter for this host.')
        if value == MANAGER:
            python = manager_python()
            if python is None:
                raise ValueError(f'Interpreter {name!r} is the Manager interpreter, which a frozen Manager '
                                 'cannot provide. Declare a project interpreter for these suites.')
            result[name] = python
            continue
        path = root / (value[len('{project}/'):] if value.startswith('{project}/') else value)
        if not path.is_file():
            raise ValueError(f'Test interpreter {name!r} is missing: {path}. Set up the project environment first.')
        result[name] = str(path)
    return result


def _environment(route, tokens):
    # Same isolation as command steps: the Manager's own import paths never leak in.
    return {'PYTHONPATH': '', 'PYTHONHOME': '',
            **{key: _expand(value, tokens) for key, value in route['environment'].items()}}


def _inventory(route, source, interpreters, environment, cancelled):
    spec = route['inventory']
    if spec is None:
        return None
    from .bridge_process import run
    process = run([interpreters[spec['interpreter']], *spec['command']], '', cwd=str(source),
                  env={**{k: v for k, v in os.environ.items() if k not in {'PYTHONPATH', 'PYTHONHOME'}},
                       **environment}, timeout=120, cancelled=cancelled)
    if process.returncode:
        raise ValueError('Test inventory command failed with code ' + str(process.returncode) + ': '
                         + (process.stderr[-2000:] or 'No diagnostic output.'))
    if len(process.stdout) > INVENTORY_LIMIT:
        raise ValueError('Test inventory output is too large.')
    try:
        data = json.loads(process.stdout)
    except ValueError as error:
        raise ValueError('Test inventory must print one JSON object: {"schema": 1, "files": [...]}.') from error
    files = data.get('files') if isinstance(data, dict) and data.get('schema') == 1 else None
    if not isinstance(files, list):
        raise ValueError('Test inventory must print schema 1 with a files list.')
    paths = []
    for row in files:
        path = row.get('path') if isinstance(row, dict) else row
        if not isinstance(path, str) or not path or PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts:
            raise ValueError('Test inventory paths must be checkout-relative.')
        paths.append(path)
    return paths


def _files_for(paths, directory, mode):
    """The inventoried test files under a suite's directory; "." is the whole checkout."""
    if paths is None:
        return ()
    directory = directory.strip('/')
    while directory.startswith('./'):
        directory = directory[2:]
    if directory in ('', '.'):
        return tuple(paths)
    prefix = directory + '/'
    return tuple(path if mode == 'checkout' else path[len(prefix):] for path in paths if path.startswith(prefix))


def phases(descriptor, root, source, reports, *, suite=None, cancelled=lambda: False):
    """Build structure, smoke and suite phases for captured source; nothing is imported."""
    from .test_manifest import build_test_phases, resolve_test_group_suites, structure_contract
    route = route_of(descriptor)
    root, source, reports = Path(root), Path(source), Path(reports)
    group = suite or route['group']
    try:
        rows = resolve_test_group_suites(source, group)
    except ValueError as error:
        if suite and str(error).startswith('No test suites declared for group'):
            raise ValueError(f'Suite {suite!r} must list its own id in its build-tests.json groups.') from None
        raise
    contract = structure_contract(source)
    needed = {row['interpreter'] for row in rows}
    if contract:
        needed.add(contract['interpreter'])
    if route['inventory']:
        needed.add(route['inventory']['interpreter'])
    tokens = {'{source}': str(source), '{project}': str(root),
              '{manager_checkout}': str(MANAGER_SOURCE.parent)}
    interpreters = _interpreters(route, root, sorted(needed))
    environment = _environment(route, tokens)
    runner = tuple(arg if arg == '{directory}' else _expand(arg, tokens) for arg in route['runner'])
    built = build_test_phases(source, group, interpreters, runner, environment=environment)
    managed = {interpreters[name] for name in needed if _declared(route, name) == MANAGER}
    if managed:
        # Suites on the Manager's interpreter test the running Manager's own source root.
        built = tuple(replace(phase, environment=dict(phase.environment, PYTHONPATH=str(MANAGER_SOURCE)))
                      if phase.argv[0] in managed else phase for phase in built)
    inventory_environment = environment
    if route['inventory'] and _declared(route, route['inventory']['interpreter']) == MANAGER:
        inventory_environment = dict(environment, PYTHONPATH=str(MANAGER_SOURCE))
    inventory = _inventory(route, source, interpreters, inventory_environment, cancelled)
    directories = {row['id']: row['directory'] for row in rows}
    labels = {row['id']: row['label'] for row in descriptor.get('test_suites', ()) if isinstance(row, dict)}
    mode = (route['inventory'] or {}).get('paths', 'suite')
    reports.mkdir(parents=True, exist_ok=True)
    result = []
    for phase in built:
        if phase.id == 'test-structure':
            # The checker only reads source. Inheriting a delivery plan's effect would
            # turn it into an undeclared external step.
            result.append(replace(phase, effect='inspect', label='Check test labels',
                                  description='Every test source declares its test stage; no test is imported.'))
            continue
        smoke = phase.id.endswith('.smoke')
        name = phase.id[:-len('.smoke')] if smoke else phase.id
        junit = str(reports / (phase.id + '.xml'))
        timing = str(reports / (phase.id + '.json'))
        values = {'{junit}': junit, '{json}': timing, '{suite}': name, **tokens}
        extra = tuple(_expand(arg, values) for arg in route['report_args'])
        artifacts = {junit: 'junit', **({timing: 'json'} if '{json}' in route['report_args'] else {})}
        result.append(replace(phase, argv=(*phase.argv, *extra), artifacts=tuple(artifacts),
                              artifact_types=artifacts, test_files=_files_for(inventory, directories[name], mode),
                              label=labels.get(name, name) + (' (smoke)' if smoke else ''),
                              skipped_tests=route.get('skipped_tests', 'allow'),
                              expected_skips=tuple(route.get('expected_skips', ()))))
    return tuple(result)


GENERATED = {'.git', '.venv', 'test-results', '__pycache__', '.DS_Store'}


def _capture(root, names, snapshot, cancelled, include_ignored=False):
    # Local test runs leave bytecode caches and results beside test source; they are
    # never test inputs, so the route skips them instead of refusing the capture.
    from .command_project import copy_snapshot, inventory, skips_ignored
    skip = skips_ignored(root, include_ignored)
    files = {name: path for name, path in inventory(root, names, public_only=False, skip=skip).items()
             if not GENERATED.intersection(PurePosixPath(name).parts)}
    return copy_snapshot(root, files, snapshot, cancelled)


def _digest(hashes):
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def _source_names(descriptor):
    route = route_of(descriptor)
    return route['source'] if route['source'] is not None else descriptor['commands']['source']


def test_plan(project, operation, target, backend, values, cancelled=lambda: False):
    """Serve the route operation from a fresh working-tree capture; no adapter is called."""
    descriptor, route = project.descriptor, route_of(project.descriptor)
    if backend != 'Local':
        raise ValueError('The Manager test route runs on this host; choose the Local backend.')
    suite = values.get('suite') or None
    # Run overrides and workflow options are adapter inputs the route never reads;
    # anything that would narrow or redirect the captured source is refused.
    for key in ('revision', 'pattern', 'release_tag', 'build_override'):
        value = values.get(key)
        if value and not (key == 'revision' and value == 'working-tree'):
            raise ValueError(f'The Manager test route runs complete working-tree suites; remove {key}.')
    output = project.checked_results_directory()
    workspace = output / ('prepared-' + uuid4().hex)
    snapshot = workspace / 'source'
    snapshot.mkdir(parents=True)
    try:
        hashes = _capture(project.root, _source_names(descriptor), snapshot, cancelled,
                          include_ignored=route.get('include_ignored', False)
                          or (descriptor.get('commands') or {}).get('include_ignored', False))
        if 'command_storage' in descriptor:
            from .command_storage import check_fresh_scope
            check_fresh_scope(workspace, descriptor['command_storage'], operation)
        checks = phases(descriptor, project.root, snapshot, workspace / 'reports', suite=suite, cancelled=cancelled)
        identity = {'files_sha256': hashes, 'selection': 'captured working-tree',
                    'test_route': dict(group=suite or route['group'],
                                       route_sha256=_digest(route))}
        from .command_project import cache_slot
        return Plan(descriptor['name'], operation, identity, checks, str(workspace), backend=backend, effect='test',
                    max_workers=route['max_workers'], **cache_slot(descriptor, [operation]))
    except BaseException:
        shutil.rmtree(workspace, ignore_errors=True)
        raise


def gate_phases(project, workspace, cancelled=lambda: False):
    """``(checks, evidence, folder)``: the route group's test phases for a plan in ``workspace``,
    and the folder made for them under it.

    Command projects test the same snapshot the build captured, unless the route
    declares its own source; bridge projects get a separate test capture.
    """
    descriptor, route = project.descriptor, route_of(project.descriptor)
    workspace = Path(workspace)
    if not workspace.is_absolute() or not workspace.is_dir():
        raise ValueError('Test gates need the plan\'s local workspace directory.')
    directory = workspace / ('test-route-' + uuid4().hex)
    directory.mkdir()
    try:
        if 'commands' in descriptor and route['source'] is None:
            snapshot, captured = workspace / 'source', None
            if not snapshot.is_dir():
                raise ValueError('Command plan source snapshot is missing.')
        else:
            snapshot = directory / 'source'
            snapshot.mkdir()
            captured = _capture(project.root, _source_names(descriptor), snapshot, cancelled,
                                include_ignored=route.get('include_ignored', False)
                                or (descriptor.get('commands') or {}).get('include_ignored', False))
        checks = phases(descriptor, project.root, snapshot, directory / 'reports', cancelled=cancelled)
        evidence = dict(group=route['group'], route_sha256=_digest(route),
                        source='build snapshot' if captured is None else 'separate working-tree capture')
        if captured is not None:
            evidence['files_sha256'] = _digest(captured)
        return tuple(checks), evidence, directory
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def with_gates(project, plan, cancelled=lambda: False):
    """Put the route group's phases ahead of an adapter or command plan.

    Every root step (no dependencies, not cleanup) depends on all gate phases.
    """
    checks, evidence, directory = gate_phases(project, plan.workspace, cancelled)
    try:
        names = {phase.id for phase in checks}
        clashes = sorted(names & {phase.id for phase in plan.phases})
        if clashes:
            raise ValueError('The plan already has test step(s) ' + ', '.join(clashes) +
                             '; remove the adapter\'s own test gates or this operation from test_route.before.')
        ordered = tuple(phase.id for phase in checks)
        gated = tuple(replace(phase, dependencies=ordered)
                      if not phase.dependencies and not phase.always else phase for phase in plan.phases)
        changes = dict(phases=(*checks, *gated))
        if plan.journey:
            # Each platform's validation includes the gate suites, so journey outcomes show them.
            suites = [phase.id for phase in checks if phase.kind == 'test']
            changes['journey'] = dict(plan.journey, platforms={
                target: [*suites, *(step for step in steps if step not in suites)]
                for target, steps in plan.journey['platforms'].items()})
        return replace(plan, **changes), evidence
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
