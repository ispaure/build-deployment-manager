# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Private registrations; reading a descriptor never imports project code."""
import copy
import hashlib
import json
import re
import os
from pathlib import Path
import sys
from uuid import uuid4

from .configuration_files import check_registry, ensure_named_projects, folder_name
from .locking import workspace_lock
from .profiles import load_profile, save_profile


def config_directory():
    """Return the per-user BuildDeploymentManager configuration folder for this OS."""
    if sys.platform == 'darwin':
        base = Path.home() / 'Library/Application Support'
    elif os.name == 'nt':
        base = Path(os.environ.get('APPDATA', Path.home() / 'AppData/Roaming'))
    else:
        base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    return base / 'BuildDeploymentManager'


def cache_directory():
    """Per-user cache for re-downloadable data, outside every checkout."""
    if sys.platform == 'darwin':
        base = Path.home() / 'Library/Caches'
    elif os.name == 'nt':
        base = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'Cache'
    else:
        base = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
    return base / 'BuildDeploymentManager'


def validate_preset_name(name):
    """1–100 characters and no "&": menus and buttons read it as a shortcut marker."""
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise ValueError('Enter a preset name of 1–100 characters.')
    if '&' in name:
        raise ValueError('Preset names cannot contain "&"; write "and" instead.')


def project_tools_directory(project_id):
    """Return a project's private toolchain cache; worktrees of one project share it.

    The operating system may clear caches under storage pressure. Keep only
    re-downloadable toolchains here, never counters, settings or evidence.
    """
    if not isinstance(project_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,199}', project_id):
        raise ValueError('Project ID cannot name a tools directory.')
    return cache_directory() / 'tools' / project_id


def read_project_descriptor(root):
    """Read and validate a checkout's build-project.json; return it with its SHA-256 digest.

    Only JSON is read; no project code is imported. Declared paths must stay inside the checkout,
    and an oversized, non-API-1 or invalid descriptor raises ValueError. Command projects are
    returned normalized.
    """
    root = Path(root).expanduser().resolve()
    path = root / 'build-project.json'
    if not path.is_file():
        raise ValueError('Project descriptor is missing; locate a checkout containing build-project.json.')
    if path.stat().st_size > 262144:raise ValueError('Project descriptor is too large.')
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data,dict):raise ValueError('Project descriptor must be a JSON object.')
    if data.get('schema') != 1 or data.get('adapter_api') != 1:
        raise ValueError('Unsupported project/adapter schema; API 1 is required.')
    from .test_storage import evidence_root
    if 'results' in data:
        evidence_root(root, data['results'])
    if 'adapter_actions' in data and (not isinstance(data['adapter_actions'], list) or any(not isinstance(v, str) or not v for v in data['adapter_actions'])):
        raise ValueError('Adapter actions must be a list of supported action names.')
    evidence = data.get('test_evidence', [])
    if not isinstance(evidence, list) or any(not isinstance(value, str) or not value for value in evidence):
        raise ValueError('Test evidence must list checkout-relative folders.')
    if evidence:
        for value in evidence:
            evidence_root(root, value)
    legacy = data.get('legacy_results', [])
    if not isinstance(legacy, list) or any(not isinstance(value, str) or not value for value in legacy):
        raise ValueError('Legacy result folders must be a list of checkout-relative paths.')
    if legacy:
        for value in legacy:
            evidence_root(root, value)
    if 'host_tools' in data:
        from .host_tools import validate_declared
        validate_declared(data['host_tools'])
    if 'layout' in data:
        from .project_layout import validate as validate_layout
        validate_layout(data['layout'])
    if 'work_classes' in data:
        from .scheduler import validate_patterns
        validate_patterns(data['work_classes'])
    if 'priority' in data:
        from .work_queue import priority_name
        if not isinstance(data['priority'], str) or priority_name(data['priority']) != data['priority']:
            raise ValueError('A project priority is low, normal or high.')
    if 'work_limits' in data:
        from .work_queue import validate_limits
        validate_limits(data['work_limits'])
    if 'buildkit_api' in data:
        from .buildkit import mismatch
        if mismatch(data['buildkit_api']):
            raise ValueError(mismatch(data['buildkit_api']))
    from .apple_signing import spec as apple_signing
    apple_signing(data)
    if 'commands' in data:
        from .command_project import normalize
        if not all(isinstance(data.get(k), str) and data[k] for k in ('project_id', 'name')):
            raise ValueError('Declare project identity and name.')
        return normalize(data), hashlib.sha256(raw).hexdigest()
    if type(data.get('dynamic_run_inputs', False)) is not bool:
        raise ValueError('Dynamic run inputs must be explicitly enabled or disabled.')
    if not all(isinstance(data.get(k), str) and data[k] for k in ('project_id', 'name', 'bridge')):
        raise ValueError('Project identity, interpreter and bridge must be declared.')
    interpreter = data.get('interpreter')
    if isinstance(interpreter, dict):
        interpreter = interpreter.get(sys.platform)
    if not isinstance(interpreter, str) or not interpreter:
        raise ValueError('No project interpreter is declared for this host.')
    for value in (data['bridge'], interpreter):
        candidate = Path(value)
        if candidate.is_absolute() or '..' in candidate.parts or '\\' in value or ':' in value:
            raise ValueError('Descriptor paths must be checkout-relative.')
    capabilities = data.get('capabilities')
    from .adapter_sdk import validate_capabilities
    validate_capabilities(capabilities)
    from .test_results import validate_suites
    validate_suites(data.get('test_suites', []), capabilities)
    from .journeys import validate_capability
    validate_capability(data.get('journey'), capabilities)
    from .run_fields import validate_fields
    from .apple_signing import run_fields as signing_fields
    if signing_fields(data):
        data['run_fields'] = [*data.get('run_fields', []), *signing_fields(data)]
    validate_fields(data.get('run_fields', []), capabilities, data.get('journey'))
    if 'test_route' in data:
        from .test_route import validate as validate_test_route
        data['test_route'] = validate_test_route(data, capabilities)
    if not (root/data['bridge']).resolve().is_relative_to(root):
        raise ValueError('Project bridge must remain inside its checkout.')
    return data, hashlib.sha256(raw).hexdigest()


class Registry:
    """The user's private project registrations, stored under the configuration folder."""
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else config_directory()
        self.path = self.directory / 'configuration' / 'projects' / 'index.json'

    def _index(self):
        ensure_named_projects(self.directory)
        if not self.path.is_file():
            raise ValueError('Missing configuration/projects/index.json; restore the configuration backup.')
        index = load_profile(self.path)
        names = index.get('projects')
        if (set(index) - {'projects', 'selected'} or not isinstance(names, dict)
                or any(not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', key) for key in names)
                or any(not self._valid_path(path) for path in names.values())
                or len({path.split('/')[0].casefold() for path in names.values()}) != len(names)):
            raise ValueError('Invalid registration index.')
        return index

    @staticmethod
    def _valid_path(path):
        if not isinstance(path, str) or len(path.split('/')) != 2:
            return False
        name, filename = path.split('/')
        return (name == folder_name(name) and name.casefold() != 'index.json' and
                re.fullmatch(r'registration(?:-[a-f0-9]{32})?\.json', filename) is not None)

    def _registrations(self, index):
        rows = {}
        for key, name in index['projects'].items():
            path = self.path.parent / name
            if not path.is_file():
                raise ValueError(f'Missing checkout registration: {path}')
            rows[key] = load_profile(path)
            if rows[key].get('name') != path.parent.name:
                raise ValueError(f'Registration name must match its project folder: {path}')
        data = dict(index, projects=rows)
        check_registry(data)
        return data

    def read(self):
        """Return the validated index with every project's registration loaded in place."""
        return self._registrations(self._index())

    def mutate(self, action):
        """Apply action to a copy of the registrations under the registry lock, then save changes.

        Folder names must be unique and stay fixed for existing projects. A compound change writes
        fresh registration files before publishing one new index. Return the action's result.
        """
        ensure_named_projects(self.directory)
        with workspace_lock(self.directory / 'registry.lock'):
            index = self._index()
            before = self._registrations(index)
            data = copy.deepcopy(before)
            result = action(data)
            check_registry(data)
            names = {}
            used = {'index.json'}
            for key, row in data['projects'].items():
                name = row['name']
                if name != folder_name(name) or name.casefold() in used:
                    raise ValueError('Choose a unique project name suitable for a folder.')
                used.add(name.casefold())
                if key in before['projects'] and before['projects'][key]['name'] != name:
                    raise ValueError('An existing registration must keep its project folder name.')
                if key not in before['projects'] and (self.path.parent / name).exists():
                    raise ValueError('That project folder already exists. Choose a different registration name.')
                names[key] = index['projects'].get(key, f'{name}/registration.json')
            changed = {key: row for key, row in data['projects'].items()
                       if row != before['projects'].get(key)}
            updated = dict(data, projects=names)
            # One ordinary edit replaces its file in place. Compound mutations
            # stage existing rows under fresh names, then publish one index.
            compound = len(changed) > 1 or updated != index
            for key, row in changed.items():
                if compound and key in index['projects']:
                    names[key] = f"{row['name']}/registration-{uuid4().hex}.json"
                save_profile(self.path.parent / names[key], row, allowed=row.keys())
            if updated != index:
                save_profile(self.path, updated, allowed={'projects', 'selected'})
            return result

    def add(self, root, *, name=None):
        """Register a checkout, or re-trust its existing registration, and return its key.

        A changed project identity or a conflicting name raises ValueError. A new registration is
        selected when no project is.
        """
        root = str(Path(root).expanduser().resolve())
        descriptor, descriptor_digest = read_project_descriptor(root)
        def update(data):
            for key, row in data['projects'].items():
                if row['root'] == root:
                    if descriptor['project_id'] != row['project_id']:
                        raise ValueError('Project identity changed; remove and register this checkout again.')
                    if name and name != row['name']:
                        raise ValueError('This checkout already has a registered name: ' + row['name'])
                    row.update(descriptor=descriptor_digest, trusted=True)
                    return key
            label = name if name is not None else folder_name(descriptor['name'])
            if label.casefold() in {r['name'].casefold() for r in data['projects'].values()}:
                raise ValueError('Project name already registered. Choose a distinct registration name for this checkout.')
            key = str(uuid4())
            data['projects'][key] = dict(root=root, project_id=descriptor['project_id'],
                name=label, descriptor=descriptor_digest, trusted=True, selections={})
            data.setdefault('selected', key)
            return key
        return self.mutate(update)

    def locate(self, key, root):
        """Point a registration at a moved checkout with the same project identity and trust it."""
        descriptor, descriptor_digest = read_project_descriptor(root)
        def update(data):
            row = data['projects'][key]
            if descriptor['project_id'] != row['project_id']:
                raise ValueError('The located checkout has a different project identity.')
            resolved = str(Path(root).expanduser().resolve())
            if any(k != key and r['root'] == resolved for k,r in data['projects'].items()):
                raise ValueError('That checkout is already registered.')
            row.update(root=resolved, descriptor=descriptor_digest, trusted=True)
        self.mutate(update)

    def trust(self, key, *, expected_digest=None):
        """Trust a registration's current descriptor; a given expected_digest must match it."""
        def update(data):
            row = data['projects'][key]
            descriptor, descriptor_digest = read_project_descriptor(row['root'])
            if descriptor['project_id'] != row['project_id']:
                raise ValueError('Project identity changed; remove and register this checkout again.')
            if expected_digest is not None and descriptor_digest != expected_digest:
                raise ValueError('The descriptor changed during review. Review it again.')
            row.update(trusted=True, descriptor=descriptor_digest)
        self.mutate(update)

    @staticmethod
    def _require_trusted(row, key):
        # Registration trust covers later descriptor updates, as it does for runs.
        if row.get('trusted') is not True:
            raise ValueError('Storage requires a trusted registration. '
                             f'Review it with build-manager inspect {key} before build-manager trust {key}.')

    def set_results_layout(self, key, layout):
        """Select the run writer for one registered checkout, retaining both histories after cutover."""
        from .test_storage import checked_writer, layout_roots
        if layout not in ('tmp', 'descriptor'):
            raise ValueError('Choose the tmp or descriptor results layout.')
        def update(data):
            row = data['projects'][key]
            root = Path(row['root'])
            descriptor, _ = read_project_descriptor(root)
            if descriptor['project_id'] != row['project_id']:
                raise ValueError('Project identity changed; register the intended checkout.')
            self._require_trusted(row, key)
            directory = checked_writer(root, layout_roots(root, descriptor, layout)[0])
            if layout == 'tmp' or 'results_layout' in row:
                row['results_layout'] = layout
            return dict(layout=layout, directory=str(directory))
        return self.mutate(update)

    def select(self, key, *, run_active=False, active=False):
        """Select a registration; refuse while a run is active or when the key is unknown."""
        # Older automation calls use active for the same active-run guard.
        if run_active or active:
            raise ValueError('Wait for the active run to finish before switching projects.')
        def update(data):
            if key not in data['projects']:
                raise ValueError('Unknown project registration.')
            data['selected'] = key
        self.mutate(update)

    @staticmethod
    def validate_selections(choices):
        """Raise ValueError unless choices hold only known, well-typed fields and no secrets."""
        from .credentials import reject_secrets
        lists = {'selected_platforms', 'selected_destinations'}
        mappings = {'platform_backends', 'run_overrides', 'run_options'}
        allowed = {'operation', 'platform', 'backend', 'revision', 'pattern', 'release_tag',
                   'suite', 'goal', 'build_override'} | lists | mappings
        def valid(name, value):
            if name == 'build_override':
                return type(value) is int and 0 <= value <= 2147483647
            if name in mappings:
                expected = bool if name == 'run_options' else str
                return isinstance(value, dict) and all(isinstance(k, str) and type(v) is expected
                                                       for k, v in value.items())
            return (isinstance(value, list) and all(isinstance(item, str) for item in value)
                    if name in lists else isinstance(value, str))
        if not isinstance(choices, dict) or set(choices) - allowed or not all(valid(name, value) for name, value in choices.items()):
            raise ValueError('Invalid project selections.')
        reject_secrets(choices)

    def save_selections(self, key, choices):
        """Validate and store a project's workflow selections."""
        self.validate_selections(choices)
        def update(data):
            data['projects'][key]['selections'] = dict(choices)
        self.mutate(update)

    selections = save_selections  # Compatibility for ManagerAPI.registry callers.

    def save_preset(self, key, name, choices):
        """Validate and store selections as a named project preset, replacing any of that name."""
        validate_preset_name(name)
        self.validate_selections(choices)
        def update(data):
            data['projects'][key].setdefault('presets', {})[name.strip()] = dict(choices)
        self.mutate(update)

    def delete_preset(self, key, name):
        """Remove a named preset from a project; a missing preset is ignored."""
        def update(data):
            data['projects'][key].setdefault('presets', {}).pop(name, None)
        self.mutate(update)

    def remove(self, key):
        """Drop a registration; when it was selected, select the first remaining one, if any."""
        def update(data):
            data['projects'].pop(key)
            if data.get('selected') == key:
                data['selected'] = next(iter(data['projects']), None)
        self.mutate(update)

    def project_key(self, selector=None):
        """Return the registration key matching a key, project ID, name or checkout path.

        Without a selector the selected project is used; anything but one match raises ValueError.
        """
        data = self.read()
        selector = selector or data.get('selected')
        if selector in data['projects']:
            return selector
        matches = [key for key, row in data['projects'].items()
                   if selector in (row['project_id'], row['name'], row['root'])]
        if not matches and isinstance(selector, str) and selector:
            # Registration canonicalizes paths. Resolve user-supplied aliases
            # (including macOS /var -> /private/var) the same way on lookup.
            root = str(Path(selector).expanduser().resolve())
            matches = [key for key, row in data['projects'].items() if row['root'] == root]
        if not matches:
            raise ValueError(f'No registered project matches {selector!r}. Give a registration name, project '
                             'ID, key or checkout path; build-manager list shows them.' if selector else
                             'No project is selected. Give a registration name, project ID, key or checkout path.')
        if len(matches) > 1:
            raise ValueError(f'{selector!r} matches {len(matches)} registrations (' + ', '.join(sorted(matches))
                             + '). Give one by its key or checkout path.')
        return matches[0]

    def resolve(self, key=None, *, trusted=False, storage=False, reviewed=False):
        """Return the registration and live descriptor.

        storage refuses registrations that were never trusted. Descriptor
        updates after trust are accepted, as for runs. reviewed is the former
        name of storage and is kept for older callers.
        """
        data = self.read()
        key = key or data.get('selected')
        row = dict(data['projects'][key])
        descriptor, descriptor_digest = read_project_descriptor(row['root'])
        if descriptor['project_id'] != row['project_id']:
            raise ValueError('Project identity changed; register the intended checkout.')
        if storage or reviewed:
            self._require_trusted(row, key)
        # Registration authorizes this checkout, including older registrations
        # and descriptor updates. Inspection and identity checks still apply.
        row['trusted'] = True
        row['descriptor'] = descriptor_digest
        return row, descriptor
