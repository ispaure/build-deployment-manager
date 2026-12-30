# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Explicit scaffolding and staged readiness diagnostics; never runs a workload."""
import json
from pathlib import Path
import re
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


def probe_adapter(registry, project=None, *, prepare_plan_matrix=None):
    """Explicit trusted settings probe, and a planning matrix that never executes the plans.

    A command project prepares a plan for every operation unless ``prepare_plan_matrix`` is
    False: its captures are the Manager's own and are removed when the check ends. An adapter
    project prepares only when asked, since its preparation may capture sources or invoke
    project retention. Settings writes, verification plans and workload commands never run.
    The status is ``not_checked`` when nothing was prepared and ``passed_with_warnings`` when a
    step reads an undefined name or tracked files are outside the captured source.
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
    command = 'commands' in bridge.descriptor
    if prepare_plan_matrix is None:
        prepare_plan_matrix = command
    warnings = []
    if prepare_plan_matrix:
        for target in bridge.platforms:
            for operation in bridge.operations_for(target):
                for backend in bridge.backend_options(target, operation):
                    selections = [''] + [row['id'] for row in bridge.test_suites
                        if target in row['platforms'] and operation in row['operations']]
                    for suite in selections:
                        choice = dict(target=target, operation=operation, backend=backend, suite=suite)
                        try:
                            # A check runs nothing, so it never moves or commits submodules.
                            plan = bridge.make_plan(operation, target, backend, update_submodules=False,
                                                    **({'suite': suite} if suite else {}))
                            if command:
                                # Nothing runs this plan: its capture is removed with its receipt.
                                discard_command_preparation(bridge, plan)
                            if plan.project != bridge.descriptor['name']:
                                raise ValueError('Plan belongs to another project.')
                            check = dict(choice, status='prepared', identity=plan.identity)
                            if plan.source.get('undefined_names'):
                                # Checked on the captured source: a file left out of it shows here.
                                check['undefined_names'] = plan.source['undefined_names']
                            from .scheduler import explain
                            # Which host-wide work class each step queues in, and why.
                            check['work_classes'] = explain(plan)
                            checks.append(check)
                        except (OSError, ValueError, RuntimeError, KeyError) as error:
                            checks.append(dict(choice, status='failed', error=str(error)))
        if not checks:
            checks.append(dict(status='failed', error='No operation/backend combinations are available on this host.'))
    message = ('Settings protocol loaded. Prepared plans were checked without running them; native readiness is not certified.'
               if checks else 'Settings protocol loaded, but no plan was prepared: the build procedure is not checked. '
               'Run check-project --prepare.')
    optional = {key: result[key] for key in ('operations', 'unavailable', 'missing') if result.get('unavailable')}
    if optional:
        message += ' ' + result['message']
    if command:
        from .step_names import check_operations
        names = check_operations(bridge.root, bridge.descriptor)
        for check in checks:
            if check.get('undefined_names'):
                names.setdefault(check['operation'], [])
                names[check['operation']] = sorted(set(names[check['operation']]) | set(check['undefined_names']))
        if names:
            # A warning, since a name may come from somewhere this cannot see; --strict fails on it.
            optional['undefined_names'] = names
            warnings.append('Step scripts read undefined names, which fail when reached: '
                            + '; '.join(f'{operation}: ' + ', '.join(rows) for operation, rows in names.items()))
        from .command_project import LARGE_IGNORED_BYTES, ignored_under_source, source_coverage
        coverage = source_coverage(bridge.root, bridge.descriptor)
        if coverage is not None:
            optional['source_coverage'] = coverage
            ignored = ignored_under_source(bridge.root, bridge.descriptor)
            if ignored:
                total = sum(row['bytes'] for row in ignored)
                included = bridge.descriptor['commands'].get('include_ignored', False)
                optional['ignored_under_source'] = dict(captured=included, bytes=total, paths=ignored[:20])
                if included and total >= LARGE_IGNORED_BYTES:
                    warnings.append(f'commands.include_ignored copies {total / 1048576:.0f} MB of Git-ignored files '
                                    'into every capture, the largest: ' + ', '.join(row['path'] for row in ignored[:5]))
            if coverage['uncovered']:
                shown = coverage['uncovered'][:10]
                warnings.append(f"{coverage['uncovered_count']} tracked file(s) are neither captured by "
                                'commands.source nor listed in commands.excluded: ' + ', '.join(shown)
                                + (', …' if coverage['uncovered_count'] > len(shown) else ''))
    from .project_layout import check as check_layout
    layout = check_layout(bridge.root, bridge.descriptor)
    if layout:
        # The standard layout (docs/development/project-layout.md); --strict fails on these too.
        optional['layout'] = layout
        warnings.extend('Layout: ' + row['message'] + '.' for row in layout)
    from .app_store_connect import KEY_FIELD, REFERENCE_FIELD, key_pair_problem
    paired = key_pair_problem(rows.get(REFERENCE_FIELD, {}).get('value'), rows.get(KEY_FIELD, {}).get('value'))
    if paired:
        # A key file and key ID from two keys: every App Store Connect request would be refused.
        optional['settings_problems'] = [dict(field=KEY_FIELD, message=paired)]
        warnings.append('Settings: ' + paired)
    distribution = distribution_profiles(bridge)
    if distribution is not None:
        # Before a release run: the App Store profiles a TestFlight export signs with.
        optional['apple_distribution'] = distribution
        # A missing App Store profile is information: the first automatic export or a download fixes it.
        warnings.extend('Distribution signing: ' + problem for problem in distribution['problems'])
    if warnings:
        message += ' Warning: ' + ' '.join(warnings)
    status = ('failed' if any(c['status'] == 'failed' for c in checks) else 'not_checked' if not checks
              else 'passed_with_warnings' if warnings else 'passed')
    return dict(stage='adapter_loaded', status=status, settings_fields=len(rows), plans=checks,
                workloads_executed=False, warnings=warnings, **optional, message=message)


RELEASE_PROVIDERS = {'testflight', 'app-store'}


def releases_to_app_store(descriptor, operations=()):
    """Whether a project ships through TestFlight or the App Store: a destination or an operation says so."""
    destinations = (descriptor.get('journey') or {}).get('destinations') or {}
    if any(isinstance(row, dict) and row.get('provider') in RELEASE_PROVIDERS for row in destinations.values()):
        return True
    return any(re.search(r'testflight|app store', name, re.I) for name in operations)


def distribution_profiles(bridge):
    """`signing check-profiles --distribution` for a project that ships to TestFlight; None otherwise.

    ``problems`` are faults in installed App Store profiles (team, app ID, expiry, capabilities,
    App Groups, iCloud), which check-project warns about and --strict fails on. Bundles with no
    installed profile go to ``not_installed`` with ``note``, which names the fixes and fails nothing.
    """
    from . import apple_signing
    from .buildkit import signing
    operations = {operation for target in bridge.platforms for operation in bridge.operations_for(target)}
    if not apple_signing.spec(bridge.descriptor) or not releases_to_app_store(bridge.descriptor, operations):
        return None
    values = signing.values(apple_signing.build_values(bridge.descriptor, bridge.settings_profile_path(),
                                                       refresh=False))
    platforms = ['ios'] + (['tvos'] if any(row.get('platform') == 'tvos' for row in values['targets']) else [])
    report = dict(bundles=[], problems=[], not_installed=[])
    for platform in platforms:
        found = signing.check_profiles(values, distribution=True, platform=platform)
        for row in found['bundles']:
            report['bundles'].append(row)
            if row['installed']:
                report['problems'] += [f'{row["bundle_id"]}: {problem}' for problem in row['problems']]
            else:
                report['not_installed'].append(row['bundle_id'])
    if report['not_installed']:
        report['note'] = signing.missing_store_profiles(report['not_installed'])
    return report


def discard_command_preparation(bridge, plan):
    """Remove a command workspace prepared only to be checked, with its storage receipt and lock."""
    import shutil
    from .locking import operation_lock_path
    workspace = Path(plan.workspace).resolve()
    if workspace.parent != Path(bridge.results_directory).resolve() or not workspace.name.startswith('prepared-'):
        return
    shutil.rmtree(workspace, ignore_errors=True)
    for path in (workspace.parent / ('.' + workspace.name + '.command-storage.json'), operation_lock_path(workspace)):
        path.unlink(missing_ok=True)


def check_adapter(registry, project=None, *, prepare=None):
    """Compatibility entry point for the original adapter probe."""
    return probe_adapter(registry, project, prepare_plan_matrix=prepare)
