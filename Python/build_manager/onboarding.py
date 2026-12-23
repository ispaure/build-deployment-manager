# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Explicit scaffolding and staged readiness diagnostics; never runs a workload."""
import json
from pathlib import Path
import shutil
import sys

from .registry import read_project_descriptor


def scaffold(root, name, project_id, argv):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError('Choose an existing project directory.')
    descriptor = dict(schema=1, adapter_api=1, project_id=project_id, name=name,
        results='tmp/build-manager/runs',
        commands=dict(source=[], operations={'Check': [dict(id='check', argv=argv, effect='test')]}))
    from .command_project import normalize
    normalize(descriptor)
    # Exclusive create: never overwrite an integration, including a dangling link.
    path = root / 'build-project.json'
    with path.open('x') as stream:
        json.dump(descriptor, stream, indent=2)
        stream.write('\n')
    return dict(path=str(path), status='created', next='Declare public source paths and review the command, then add this project.')


def operation_readiness(root, descriptor):
    """Per command operation: whether each step's executable exists, and those missing.

    Executables inside the captured source or output are checked when preparing.
    """
    root = Path(root).resolve()
    result = {}
    for name, rows in descriptor['commands']['operations'].items():
        missing = []
        for row in rows:
            exe = row['argv'][0].replace('{project}', str(root))
            if '{source}' in exe or '{output}' in exe:
                continue
            if not shutil.which(exe) and exe not in missing:
                missing.append(exe)
        result[name] = dict(ready=not missing, missing=missing)
    return result


def readiness(root, descriptor=None):
    """Static facts only. An existing interpreter is not an adapter import check."""
    root = Path(root).resolve()
    if descriptor is None:
        descriptor, _ = read_project_descriptor(root)
    if 'commands' in descriptor:
        from .command_project import inventory
        try:
            inventory(root, descriptor['commands']['source'])
        except (OSError, ValueError) as error:
            return dict(stage='prerequisites_missing', ready=False, missing=[], message=str(error))
        operations = operation_readiness(root, descriptor)
        unavailable = sorted(name for name, row in operations.items() if not row['ready'])
        missing = sorted({exe for row in operations.values() for exe in row['missing']})
        # The integrated journey's builds must work; any other operation is optional.
        required = sorted({row['build'] for row in descriptor.get('journey', {}).get('destinations', {}).values()
                           if isinstance(row, dict) and isinstance(row.get('build'), str)})
        blocked = [name for name in required if name in unavailable]
        ready = not blocked and len(unavailable) < len(operations)
        if not missing:
            stage, message = 'configured', 'Commands configured; SDKs and operation readiness are checked when preparing/running work.'
        else:
            stage = 'partially_configured' if ready else 'prerequisites_missing'
            message = 'Command executables missing: ' + ', '.join(missing) + '. ' + (
                'Only ' + ', '.join(unavailable) + ' need them; every other operation can run.' if ready else
                'The journey needs ' + ', '.join(blocked) + ', which cannot run.' if blocked else
                'No operation can run.')
        return dict(stage=stage, ready=ready, missing=missing, operations=operations,
                    unavailable=unavailable, message=message)
    interpreter = descriptor['interpreter']
    python = root / (interpreter[sys.platform] if isinstance(interpreter, dict) else interpreter)
    paths = [python] + ([root / descriptor['bridge']] if descriptor.get('bridge') else [])
    missing = [str(p) for p in paths if not p.is_file()]
    return dict(stage='files_present' if not missing else 'prerequisites_missing', ready=not missing,
                missing=missing, message='Adapter files found; imports and SDK readiness have not been checked.' if not missing
                else 'Missing project interpreter or bridge: ' + ', '.join(missing))


def probe_adapter(registry, project=None, *, prepare_plan_matrix=False):
    """Explicit trusted settings probe; optional planning matrix without execution.

    Preparation may capture sources or invoke project retention. It is opt-in.
    Settings writes, verification plans and external workload commands are never run.
    """
    from .bridge import ProjectBridge
    bridge = ProjectBridge(registry, project)
    result = readiness(bridge.root)
    if bridge.supports_action('tooling_status') and (bridge.root / bridge.descriptor['bridge']).is_file():
        tooling = bridge.tooling_status()
        if not tooling['ready']:
            actions = [dict(id='tooling-status', argv=['build-manager', 'tooling', '--project', bridge.key])]
            if tooling['status'] != 'blocked' and bridge.supports_action('tooling_update'):
                actions.append(dict(id='tooling-update', argv=['build-manager', 'tooling', '--project', bridge.key,
                                                             '--update', '--confirm']))
            return dict(stage='project_tooling', status='failed', tooling=tooling,
                        message='Project tooling is unavailable. ' + tooling['message'], next_actions=actions,
                        workloads_executed=False)
    if not result['ready']:
        return dict(result, status='failed')
    rows = bridge.call('settings', timeout=30)
    if not isinstance(rows, dict) or any(not isinstance(v, dict) or 'value' not in v for v in rows.values()):
        raise ValueError('Adapter settings must map field names to rows with values.')
    checks = []
    if prepare_plan_matrix:
        for target in bridge.platforms:
            for operation in bridge.operations_for(target):
                for backend in bridge.backend_options(target, operation):
                    selections = [''] + [row['id'] for row in bridge.test_suites
                        if target in row['platforms'] and operation in row['operations']]
                    for suite in selections:
                        choice = dict(target=target, operation=operation, backend=backend, suite=suite)
                        try:
                            plan = bridge.make_plan(operation, target, backend, **({'suite': suite} if suite else {}))
                            if plan.project != bridge.descriptor['name']:
                                raise ValueError('Plan belongs to another project.')
                            checks.append(dict(choice, status='prepared', identity=plan.identity))
                        except (OSError, ValueError, RuntimeError, KeyError) as error:
                            checks.append(dict(choice, status='failed', error=str(error)))
        if not checks:
            checks.append(dict(status='failed', error='No operation/backend combinations are available on this host.'))
    message = 'Settings protocol loaded. Only explicitly prepared combinations have been checked; native readiness is not certified.'
    optional = {key: result[key] for key in ('operations', 'unavailable', 'missing') if result.get('unavailable')}
    if optional:
        message += ' ' + result['message']
    if 'commands' in bridge.descriptor:
        from .step_names import check_operations
        names = check_operations(bridge.root, bridge.descriptor)
        if names:
            # A warning: the check passes, since a name may come from somewhere this cannot see.
            optional['undefined_names'] = names
            message += (' Warning: step scripts read undefined names, which fail when reached: '
                        + '; '.join(f'{operation}: ' + ', '.join(rows) for operation, rows in names.items()))
    return dict(stage='adapter_loaded', status='failed' if any(c['status'] == 'failed' for c in checks) else 'passed',
                settings_fields=len(rows), plans=checks, workloads_executed=False, **optional, message=message)


def check_adapter(registry, project=None, *, prepare=False):
    """Compatibility entry point for the original adapter probe."""
    return probe_adapter(registry, project, prepare_plan_matrix=prepare)
