# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Declarative local commands; source membership and commands remain project policy."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
from uuid import uuid4

from .models import Phase, Plan

MANAGER_SOURCE = Path(__file__).resolve().parents[1]
# maintain: a step that updates the project's own checkout files (generated game files, caches).
LOCAL_EFFECTS = {'test', 'build', 'inspect', 'maintain'}


def relative(value):
    if (not isinstance(value, str) or not value or '\\' in value or ':' in value
            or '\x00' in value or PurePosixPath(value).is_absolute()
            or '..' in PurePosixPath(value).parts):
        raise ValueError('Use a checkout-relative POSIX path without parent traversal.')
    return value


def normalize(descriptor):
    """Derive capabilities from one operation catalog; never execute project code."""
    if not all(isinstance(descriptor.get(k), str) and descriptor[k] for k in ('name', 'project_id')):
        raise ValueError('Declare a nonempty project name and ID.')
    relative(descriptor.get('results', 'test-results/build-manager'))
    spec = descriptor['commands']
    if not isinstance(spec, dict) or not {'source', 'operations'} <= set(spec) <= {'source', 'operations', 'excluded',
                                                                                 'include_ignored', 'project_inputs'}:
        raise ValueError('Commands require source and operations, with optional excluded, project_inputs and '
                         'include_ignored.')
    if type(spec.get('include_ignored', False)) is not bool:
        raise ValueError('commands.include_ignored must be true or false.')
    if not isinstance(spec['source'], list):
        raise ValueError('Command source must be an explicit list of files/directories.')
    excluded = spec.get('excluded', [])
    if not isinstance(excluded, list) or any(not isinstance(value, str) or not value or value.startswith('/')
                                             or '..' in value.split('/') for value in excluded):
        raise ValueError('commands.excluded lists checkout-relative paths or wildcard patterns.')
    inputs = spec.get('project_inputs', [])
    if not isinstance(inputs, list) or any(not isinstance(value, str) or not value.strip('/') or value.startswith('/')
                                           or '..' in value.split('/') for value in inputs):
        raise ValueError('commands.project_inputs lists checkout-relative paths steps read from {project}.')
    for name in spec['source']:
        relative(name)
        if name == '.' or any(p in {'.git', '.venv', 'test-results', '__pycache__'} for p in PurePosixPath(name).parts):
            raise ValueError('Select public source explicitly, excluding environments and generated outputs.')
    operations = spec['operations']
    if not isinstance(operations, dict) or not operations:
        raise ValueError('Declare at least one command operation.')
    for name, rows in operations.items():
        if not isinstance(name, str) or not name or not isinstance(rows, list) or not rows:
            raise ValueError('Each named operation needs steps.')
        phases = []
        for row in rows:
            allowed = {'id', 'argv', 'effect', 'dependencies', 'timeout', 'artifacts', 'artifact_types', 'cwd', 'environment'}
            if not isinstance(row, dict) or set(row) - allowed:
                raise ValueError('Unsupported command step field.')
            if not isinstance(row.get('effect'), str) or row.get('effect') not in LOCAL_EFFECTS:
                raise ValueError('Command projects support explicit test/build/inspect/maintain effects; '
                                 'delivery needs an adapter.')
            if not isinstance(row.get('argv'), list):
                raise ValueError('Commands use argument arrays, never shell strings.')
            environment = row.get('environment', {})
            if not isinstance(environment, dict) or any(not isinstance(k, str) or not k or not isinstance(v, str) for k, v in environment.items()):
                raise ValueError('Command environment must map names to text values.')
            if not isinstance(row.get('artifacts', []), list) or not isinstance(row.get('artifact_types', {}), dict):
                raise ValueError('Artifacts must be a list with an optional type mapping.')
            if not isinstance(row.get('dependencies', []), list) or any(not isinstance(v, str) for v in row.get('dependencies', [])):
                raise ValueError('Dependencies must be a list of step IDs.')
            if type(row.get('timeout', 600)) not in (int, float):
                raise ValueError('Command timeout must be a number.')
            if not isinstance(row.get('id'), str):
                raise ValueError('Command steps require an ID.')
            relative(row.get('cwd', '.'))
            for path in row.get('artifacts', []):
                relative(path)
            if any(v not in ('file', 'junit', 'json') for v in row.get('artifact_types', {}).values()):
                raise ValueError('Command artifact types must be file, junit or json.')
            if set(row.get('artifact_types', {})) - set(row.get('artifacts', [])):
                raise ValueError('Artifact types must name declared artifacts.')
            phases.append(Phase(**dict(row, cwd=row.get('cwd', '.'))))
        Plan(descriptor['name'], name, {}, tuple(phases), 'workspace')
    if 'command_storage' in descriptor:
        from .command_storage import validate_policy
        route = descriptor.get('test_route') or {}
        validate_policy(descriptor['command_storage'], operations,
                        tests=(route.get('operation', 'Test'),) if route else ())
    from .credentials import reject_secrets
    reject_secrets(spec)
    from .command_settings import entries
    entries(descriptor)
    if any(key in descriptor for key in ('bridge', 'interpreter')):
        raise ValueError('Command projects cannot also declare a custom adapter.')
    if 'test_suites' in descriptor and 'test_route' not in descriptor:
        raise ValueError('Command projects declare selectable suites only with a test_route.')
    expected = dict(platforms=['host'], operations=list(operations), backends={'host': ['Local']})
    result = dict(descriptor)
    if 'test_route' in descriptor:
        from .test_route import validate
        route = validate(descriptor, expected, command_operations=operations)
        expected['operations'].append(route['operation'])
        result['test_route'] = route
        from .test_results import validate_suites
        validate_suites(descriptor.get('test_suites', []), expected)
        if any(set(row['operations']) != {route['operation']} for row in descriptor.get('test_suites', [])):
            raise ValueError('Command project suites are selectable only for the test_route operation.')
    if 'command_caches' in descriptor:
        # The test route's operation can hold the cache slot like a command operation.
        from .command_caches import validate as validate_caches
        validate_caches(descriptor, expected['operations'])
    if 'capabilities' in descriptor and descriptor['capabilities'] != expected:
        raise ValueError('Command capabilities are derived from operations; remove conflicting capabilities.')
    from .apple_signing import run_fields as signing_fields
    from .run_fields import validate_fields
    fields, journey = signing_fields(descriptor), None
    if 'journey' in descriptor:
        from .command_journey import derive
        from .journeys import validate_capability
        journey, delivery_fields = derive(descriptor, operations, result.get('test_route'))
        fields = delivery_fields + fields
        validate_capability(journey, expected)
        result['journey'] = journey
    if 'run_fields' in descriptor and descriptor['run_fields'] != fields:
        raise ValueError('Command projects derive run fields from their journey and Apple signing; remove run_fields.')
    if fields:
        validate_fields(fields, expected, journey)
        result['run_fields'] = fields
    return dict(result, capabilities=expected)


# Tracked files a capture never needs: the descriptor itself and Git's own metadata files.
ALWAYS_EXCLUDED = ('build-project.json', '.git*', '*/.git*')


def source_coverage(root, descriptor):
    """Tracked files, submodules included, that commands.source does not capture.

    ``commands.excluded`` names files a capture deliberately leaves out, such as docs, as
    checkout-relative paths (a folder covers its contents) or wildcard patterns.
    ``commands.project_inputs`` names files steps read from the live checkout through
    ``{project}``, and ``layout.upstream`` an upstream codebase kept as it is: neither is
    captured, and neither counts as uncovered. Returns None when the checkout is not a Git work tree.
    """
    import subprocess
    from fnmatch import fnmatchcase
    try:
        found = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--recurse-submodules'],
                               capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if found.returncode != 0:
        return None
    spec = descriptor['commands']
    source = [name.rstrip('/') for name in spec['source']]
    from .project_layout import upstream
    excluded = [value.rstrip('/') for value in (*ALWAYS_EXCLUDED, *spec.get('excluded', []),
                                                *spec.get('project_inputs', []), *upstream(descriptor))]

    def covered(path, names, *, patterns=False):
        return any(path == name or path.startswith(name + '/')
                   or patterns and (fnmatchcase(path, name) or fnmatchcase(path, name + '/*')) for name in names)
    tracked = [name for name in found.stdout.decode('utf-8', 'surrogateescape').split('\0') if name]
    uncovered = sorted(path for path in tracked
                       if not covered(path, source) and not covered(path, excluded, patterns=True))
    return dict(tracked=len(tracked), uncovered_count=len(uncovered), uncovered=uncovered[:200])


def ignored_paths(root):
    """Untracked paths Git ignores in this checkout (folders whole), or None outside a work tree.

    A hand-run build left inside a listed folder is ignored by Git but would otherwise be copied
    into every capture. Ignored files inside submodules are not listed.
    """
    import subprocess
    try:
        found = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--others', '--ignored',
                                '--exclude-standard', '--directory'], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if found.returncode != 0:
        return None
    return {name.rstrip('/') for name in found.stdout.decode('utf-8', 'surrogateescape').split('\0') if name}


def skips_ignored(root, include_ignored=False):
    """A predicate for ``inventory``'s ``skip``: True for a Git-ignored path, unless ignored files are wanted."""
    ignored = None if include_ignored else ignored_paths(root)
    if not ignored:
        return None
    def skip(name):
        parts = name.split('/')
        return any('/'.join(parts[:index]) in ignored for index in range(1, len(parts) + 1))
    return skip


def _candidates(path, root, skip):
    yield path
    if not path.is_dir() or path.is_symlink():
        return
    if skip is None:
        yield from path.rglob('*')
        return
    for folder, directories, names in os.walk(path):
        kept = []
        for name in directories:
            item = Path(folder) / name
            if skip(item.relative_to(root).as_posix()):
                continue
            kept.append(name)
            yield item
        directories[:] = kept  # Never walk into an ignored folder.
        for name in names:
            item = Path(folder) / name
            if not skip(item.relative_to(root).as_posix()):
                yield item


LARGE_IGNORED_BYTES = 50 * 1024 * 1024


def ignored_under_source(root, descriptor):
    """Git-ignored folders and files inside commands.source, largest first, with their sizes."""
    ignored = ignored_paths(root)
    if not ignored:
        return []
    source = [name.rstrip('/') for name in descriptor['commands']['source']]
    rows = []
    for name in sorted(ignored):
        if not any(name == entry or name.startswith(entry + '/') for entry in source):
            continue
        path, size = Path(root) / name, 0
        if path.is_file() and not path.is_symlink():
            size = path.stat().st_size
        elif path.is_dir() and not path.is_symlink():
            for folder, _, files in os.walk(path):
                for file in files:
                    try:
                        size += os.lstat(os.path.join(folder, file)).st_size
                    except OSError:
                        pass
        rows.append(dict(path=name, bytes=size))
    return sorted(rows, key=lambda row: -row['bytes'])


def inventory(root, names, *, public_only=True, skip=None):
    """Reject links and escapes before creating a workspace, including linked parents.

    ``skip(relative_path)`` leaves out paths, such as Git-ignored ones, before any check.
    """
    root = Path(root).resolve()
    files = {}
    for name in names:
        relative(name)
        path = root / name
        if skip is not None and skip(name.rstrip('/')):
            continue
        for item in _candidates(path, root, skip):
            if any(p.is_symlink() for p in (item, *item.parents) if p != root and root in p.parents):
                raise ValueError('Source cannot contain symbolic links: ' + str(item))
            if not item.resolve().is_relative_to(root):
                raise ValueError('Source escapes project.')
            if not item.exists():
                raise ValueError('Declared source is missing: ' + name)
            if item.is_file():
                rel = item.relative_to(root).as_posix()
                if public_only and any(p in {'.git', '.venv', 'test-results', '__pycache__'} for p in item.relative_to(root).parts):
                    raise ValueError('Declared source contains private/runtime/generated directories: ' + rel)
                files[rel] = item
            elif not item.is_dir():
                raise ValueError('Source must contain ordinary files and directories.')
    return files


def copy_snapshot(root, files, snapshot, cancelled=lambda: False):
    """Copy an inventory into a fresh snapshot; hashes describe the copied bytes."""
    from commonUtils.runtime.streams import file_sha256
    hashes = {}
    for name, path in files.items():
        if cancelled():
            raise ValueError('Project request cancelled.')
        # Recheck immediately before copying.
        inventory(root, [name])
        target = snapshot / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        hashes[name] = file_sha256(target)
    return hashes


def prepare_workspace(root, descriptor, output_root, cancelled=lambda: False):
    """Capture the declared source into a fresh workspace; return its paths, identity and settings."""
    root = Path(root).resolve()
    files = inventory(root, descriptor['commands']['source'],
                      skip=skips_ignored(root, descriptor['commands'].get('include_ignored', False)))
    from .test_storage import layout_roots, prepare_writer
    if output_root is None:
        output_root, = layout_roots(root, descriptor, None)
    prepare_writer(root, output_root)
    workspace = output_root / ('prepared-' + uuid4().hex)
    snapshot, artifact_directory = workspace / 'source', workspace / 'artifacts'
    snapshot.mkdir(parents=True)
    artifact_directory.mkdir()
    try:
        from .identity import source_revision
        names = descriptor['commands']['source']
        before = source_revision(root, names)
        hashes = copy_snapshot(root, files, snapshot, cancelled)
        revision = source_revision(root, names)
        if before.get('commit') != revision.get('commit'):
            raise ValueError('The checkout moved to another commit while its source was captured. Prepare again.')
        identity = {'files_sha256': hashes, 'selection': 'captured working-tree', **revision,
            'commands_sha256': hashlib.sha256(json.dumps(descriptor['commands'], sort_keys=True).encode()).hexdigest()}
        return workspace, snapshot, artifact_directory, identity
    except BaseException:
        shutil.rmtree(workspace)
        raise


def command_phases(root, descriptor, operation, snapshot, artifact_directory, environment):
    """Expand one declared operation's steps against a captured snapshot."""
    def expand(text):
        # {manager} and {manager_python} let a step run the Manager's own helpers
        # (python -m build_manager.mac_guest, apple_resign, legacy_ios) with PYTHONPATH={manager}.
        return (text.replace('{source}', str(snapshot)).replace('{output}', str(artifact_directory))
                .replace('{project}', str(root)).replace('{manager_python}', sys.executable)
                .replace('{manager}', str(MANAGER_SOURCE)))
    phases = []
    for row in descriptor['commands']['operations'][operation]:
        cwd = snapshot / row.get('cwd', '.')
        if not cwd.is_dir():
            raise ValueError('Command working directory is absent from captured source.')
        artifacts = tuple(str(artifact_directory / p) for p in row.get('artifacts', []))
        phases.append(Phase(**dict(row, argv=tuple(expand(v) for v in row['argv']), cwd=str(cwd),
            environment={'PYTHONPATH': '', 'PYTHONHOME': '', **environment,
                         **{k: expand(v) for k, v in row.get('environment', {}).items()}},
            artifacts=artifacts, artifact_types={str(artifact_directory / k): v for k, v in row.get('artifact_types', {}).items()})))
    return phases


def plan_effect(phases):
    """build when any step builds, maintain when any updates local files, else test."""
    effects = {phase.effect for phase in phases}
    return 'build' if 'build' in effects else 'maintain' if 'maintain' in effects else 'test'


def cache_slot(descriptor, operations):
    """Plan resources for a run of operations that write the project's declared caches.

    The whole run holds the project's cache slot, so cache writers take turns and storage
    review cannot remove the caches under them.
    """
    writers = (descriptor.get('command_caches') or {}).get('operations', [])
    if not set(operations) & set(writers):
        return {}
    from .command_caches import resource
    return dict(resources={resource(descriptor): 1}, capacities={resource(descriptor): 1})


def settings_identity(identity, settings):
    if settings:
        identity['settings_sha256'] = hashlib.sha256(next(iter(settings.values())).encode()).hexdigest()


def make_plan(root, descriptor, values, cancelled=lambda: False, *, output_root=None, profile=None):
    allowed = {'operation', 'target', 'backend', 'revision', 'suite', 'pattern', 'release_tag', 'run_overrides', 'build_override'}
    # Journey run fields (recipients, tester notes) only apply to deliveries.
    journey_fields = {row['id'] for row in descriptor.get('run_fields', [])}
    if (set(values) - allowed or values.get('revision', 'working-tree') != 'working-tree'
            or set(values.get('run_overrides') or {}) - journey_fields
            or any(values.get(k) for k in ('suite', 'pattern', 'release_tag', 'build_override'))):
        raise ValueError('Command projects support complete working-tree operations only.')
    operation = values.get('operation')
    if (values.get('target') != 'host' or values.get('backend') != 'Local'
            or operation not in descriptor['commands']['operations']):
        raise ValueError('Unsupported command operation/target/backend.')
    root = Path(root).resolve()
    workspace, snapshot, artifact_directory, identity = prepare_workspace(root, descriptor, output_root, cancelled)
    try:
        if 'command_storage' in descriptor:
            from .command_storage import check_fresh_scope
            check_fresh_scope(workspace, descriptor['command_storage'], operation)
        from .apple_signing import run_choice, run_devices
        from .command_settings import environment as settings_environment
        signing = run_choice(descriptor, operation, values.get('run_overrides'))
        settings = settings_environment(descriptor, profile, devices=run_devices(descriptor, values), **signing)
        if signing:  # Shown in the review and kept with the run.
            identity['run_overrides'] = {'apple.' + name: 'on' if on else 'off' for name, on in signing.items()}
        phases = command_phases(root, descriptor, operation, snapshot, artifact_directory, settings)
        settings_identity(identity, settings)
        # A warning, not a refusal: the names may come from somewhere this cannot see.
        from .step_names import check_operations
        names = check_operations(snapshot, dict(commands=dict(operations={operation: descriptor['commands']['operations'][operation]})))
        if names:
            identity['undefined_names'] = names[operation]
        return Plan(descriptor['name'], operation, identity,
            tuple(phases), str(workspace), backend='Local', effect=plan_effect(phases),
            **cache_slot(descriptor, [operation]))
    except BaseException:
        shutil.rmtree(workspace)
        raise


def call(root, descriptor, action, values, cancelled=lambda: False, *, output_root=None, profile=None):
    if cancelled():
        raise ValueError('Project request cancelled.')
    if action == 'plan':
        return make_plan(root, descriptor, values, cancelled, output_root=output_root, profile=profile).data()
    if action == 'journey_plan' and 'journey' in descriptor:
        from .command_journey import plan
        return plan(root, descriptor, values, cancelled, output_root=output_root, profile=profile).data()
    from . import command_settings
    if action == 'settings':
        return command_settings.view(descriptor, profile)
    if action in {'run_defaults', 'run_choices'}:
        return {}
    if action == 'save_settings':
        if not values.get('changes') and not values.get('resets'):
            return {}
        return command_settings.save(descriptor, profile, values.get('changes', {}), values.get('resets', ()))
    raise ValueError('Command project does not support action: ' + action)
