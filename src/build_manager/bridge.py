# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Trusted adapters run in project processes, never in the manager interpreter."""
import json
import os
from pathlib import Path
import sys

from .models import Plan
from .redaction import Redactor
from .test_storage import check_storage_registration, checked_writer, layout_roots



def moved_submodules(root, source):
    """Submodules a working-tree plan records at one commit while another is checked out.

    A capture that reads each submodule from the commit's gitlink builds the recorded commit,
    not the checked-out one, so an uncommitted submodule move would otherwise go unnoticed.
    Return {path: {'recorded': sha, 'checked_out': sha}}; uninitialized submodules are skipped.
    """
    import subprocess
    links = source.get('gitlinks') if isinstance(source, dict) else None
    if source.get('selection') != 'working-tree' or not isinstance(links, dict):
        return {}
    moved = {}
    for path, recorded in sorted(links.items()):
        folder = Path(root) / path
        if not isinstance(recorded, str) or not (folder / '.git').exists():
            continue
        try:
            head = subprocess.run(['git', '-C', str(folder), 'rev-parse', '--verify', 'HEAD'], capture_output=True,
                                  text=True, timeout=30, stdin=subprocess.DEVNULL).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if head and head != recorded:
            moved[path] = dict(recorded=recorded, checked_out=head)
    return moved

class ProjectBridge:
    """Manager-side handle on one registered project: descriptor, results folder and adapter calls.

    The registry owns the registration; adapter code runs in the project's own process, never in
    the Manager interpreter.
    """
    def __init__(self, registry, key=None):
        self.registry, self.key = registry, registry.project_key(key)
        self.row, self.descriptor = registry.resolve(self.key)
        self.root = Path(self.row['root'])
        capabilities = self.descriptor['capabilities']
        self.platforms = tuple(capabilities['platforms'])
        self.operations = tuple(capabilities['operations'])
        self.description = f"{self.descriptor['name']} · {self.root} · source/destination shown in each plan"
        self.runner_directory = Path(__file__).resolve().parents[2]
        self.interpreter = sys.executable
        self.results_directory, *self.other_results_directories = layout_roots(
            self.root, self.descriptor, self.row.get('results_layout'))
        checked_writer(self.root, self.results_directory)
        self.run_options = self.descriptor.get('run_options', {})
        self.test_suites = self.descriptor.get('test_suites', [])
        self.run_fields = self.descriptor.get('run_fields', [])
        from .journeys import resolve_host_backends
        self.journey_capability = resolve_host_backends(self.descriptor.get('journey'))

    def supports_action(self, action):
        """Return whether this project supports an adapter action.

        Command projects support a fixed set plus their declared storage and journey actions; other
        projects use declared adapter_actions, else plan, settings, save_settings and verification.
        """
        if 'commands' in self.descriptor:
            if action in {'run_storage_maintenance', 'storage_retention'}:
                return 'command_storage' in self.descriptor
            if action in {'storage_inventory', 'delete_storage'}:
                return 'command_storage' in self.descriptor or 'command_caches' in self.descriptor
            journey = {'journey_plan'} if 'journey' in self.descriptor else set()
            return action in {'plan', 'settings', 'save_settings', 'run_defaults', 'run_choices', *journey}
        declared = self.descriptor.get('adapter_actions')
        return action in declared if declared is not None else action in {'plan', 'settings', 'save_settings', 'verification'}

    def tooling_status(self, *, cancelled=lambda: False):
        """Return the adapter's validated tooling status; raise ValueError if none is declared."""
        if not self.supports_action('tooling_status'):
            raise ValueError('This project does not declare a tooling bootstrap check. Follow its setup guide.')
        from .project_tooling import validate_status
        return validate_status(self.call('tooling_status', cancelled=cancelled, timeout=30))

    def update_tooling(self, *, confirmed=False, cancelled=lambda: False):
        """Run the adapter's declared tooling update and return its validated status.

        Raise ValueError unless confirmed is exactly True and the project declares the update.
        """
        if confirmed is not True:
            raise ValueError('Project tooling update requires explicit confirmation.')
        if not self.supports_action('tooling_update'):
            raise ValueError('This project does not declare a tooling bootstrap update. Follow its setup guide.')
        from .project_tooling import validate_status
        return validate_status(self.call('tooling_update', confirmed=True, cancelled=cancelled, timeout=600))

    def storage_inventory(self):
        """Return the adapter's storage inventory; raise ValueError when it is not declared."""
        if not self.supports_action('storage_inventory'):
            raise ValueError('This adapter does not declare storage inventory.')
        return self.call('storage_inventory', timeout=600)

    def delete_storage(self, selections):
        """Ask the adapter to delete the reviewed selections; raise ValueError when undeclared."""
        if not self.supports_action('delete_storage'):
            raise ValueError('This adapter does not declare storage deletion.')
        return self.call('delete_storage', selections=selections, timeout=600)

    def enroll_storage(self, kind, location):
        """Ask the adapter to enroll a storage location of the given kind and return its result.

        An adopted simulator is also recorded in the Manager's simulator ledger,
        so the disk-space view no longer lists it as unowned.
        """
        result = self.call('enroll_storage', kind=kind, location=location, timeout=60)
        if kind == 'simulator':
            from .simulator_ledger import SimulatorLedger
            SimulatorLedger().adopt(location, project_id=self.descriptor.get('project_id'),
                                    project=self.descriptor.get('name'))
        return result

    def operations_for(self, target):
        """Return the operations the descriptor offers for this target."""
        from .adapter_sdk import operations_for
        return operations_for(self.descriptor, target)

    def backend_options(self, target, operation='Test'):
        """Return the execution backends the descriptor offers for this target and operation."""
        from .adapter_sdk import backend_options
        return backend_options(self.descriptor, target, operation)

    def with_cancellation(self, cancelled):
        """A request-local bridge; concurrent UI/default reads keep their own lifetime."""
        from copy import copy
        request = copy(self)
        request._request_cancelled = cancelled
        return request

    def earlier_command_directories(self):
        """Earlier result roots holding command workspaces, keyed by a checkout-relative name prefix."""
        from .test_storage import evidence_root
        declared = [evidence_root(self.root, value) for value in self.descriptor.get('legacy_results', [])]
        found = []
        for folder in dict.fromkeys((*self.other_results_directories, *declared)):
            if folder == self.results_directory:
                continue
            try:
                folder = checked_writer(self.root, folder)
            except ValueError:
                continue
            if folder.is_dir():
                found.append((folder.relative_to(self.root).as_posix() + '/', folder))
        return found

    def delete_command_storage(self, directory, selections, cancelled):
        """Route reviewed names to the result root they were listed from."""
        from . import command_storage
        if not isinstance(selections, dict) or set(selections) != {command_storage.GROUP}:
            return command_storage.delete(self, directory, selections, cancelled)
        names = selections[command_storage.GROUP]
        if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
            return command_storage.delete(self, directory, selections, cancelled)
        routes = {directory: []}
        earlier = self.earlier_command_directories()
        for name in names:
            prefix, folder = next(((p, f) for p, f in earlier if name.startswith(p)), ('', directory))
            routes.setdefault(folder, []).append(name[len(prefix):])
        removed, skipped = [], []
        for folder, chosen in routes.items():
            if chosen:
                outcome = command_storage.delete(self, folder, {command_storage.GROUP: chosen}, cancelled)
                removed += outcome['removed']
                skipped += outcome['skipped']
        return dict(removed=removed, skipped=skipped)

    def checked_results_directory(self):
        """Return the results folder after confirming the registration is unchanged.

        Raise ValueError if the folder leaves the checkout, crosses a link or is not a directory.
        """
        check_storage_registration(self)
        return checked_writer(self.root, self.results_directory)

    def call(self, action, *, cancelled=None, timeout=300, **values):
        """Send one action to the project and return the result of its schema-1 response.

        The registration is rechecked first and any change raises ValueError. Command projects
        are served by the Manager's command runner and command storage. Other projects run their
        bridge in their own interpreter without PYTHONPATH or PYTHONHOME, after secret-shaped
        values are rejected; only a declared tooling bootstrap may fall back to the running
        Python, isolated. Cancellation is honoured before launch. Failures raise ValueError with
        redacted stderr and stdout is never echoed; storage-inventory lock contention raises
        WorkspaceBusy.
        """
        cancelled = cancelled or getattr(self, '_request_cancelled', lambda: False)
        if cancelled():
            raise ValueError('Project request cancelled.')
        preparing = action in {'plan', 'journey_plan', 'verification', 'retained_delivery_plan'}
        if preparing:
            row, descriptor = check_storage_registration(self)
            if action in {'plan', 'journey_plan'} and 'commands' in descriptor:
                # A command plan copies the checkout: keep the volume above the machine's floor first.
                from .disk_guard import ensure
                ensure(self, cancelled)
        else:
            maintenance = action in {'storage_maintenance', 'run_storage_maintenance', 'storage_retention'} or (
                action == 'delete_storage' and 'commands' in self.descriptor)
            row, descriptor = self.registry.resolve(self.key, trusted=True, storage=maintenance)
            if (row['root'] != str(self.root) or descriptor != self.descriptor
                    or maintenance and row['descriptor'] != self.row['descriptor']):
                raise ValueError('Adapter registration changed; select this project again.')
        if 'commands' in descriptor:
            if (action in {'storage_inventory', 'delete_storage', 'run_storage_maintenance', 'storage_retention'}
                    and self.supports_action(action)):
                if row.get('results_layout') != self.row.get('results_layout'):
                    raise ValueError('Project results layout changed. Reopen the project.')
                from . import command_caches, command_storage
                scratch = 'command_storage' in descriptor
                directory = checked_writer(self.root, self.results_directory) if scratch else None
                if action == 'storage_inventory':
                    rows = command_storage.inventory(self, directory, cancelled) if scratch else []
                    for prefix, earlier in self.earlier_command_directories() if scratch else ():
                        rows += [dict(row, name=prefix + row['name'])
                                 for row in command_storage.inventory(self, earlier, cancelled)]
                    if 'command_caches' in descriptor:
                        rows += command_caches.inventory(self, cancelled)
                    return rows
                if action == 'delete_storage':
                    selections = values.get('selections')
                    if (isinstance(selections, dict) and command_caches.GROUP in selections
                            and 'command_caches' in descriptor):
                        selections = dict(selections)
                        outcome = command_caches.delete(self, selections.pop(command_caches.GROUP), cancelled)
                        if selections:
                            more = self.delete_command_storage(directory, selections, cancelled)
                            outcome = dict(removed=outcome['removed'] + more['removed'],
                                           skipped=outcome['skipped'] + more['skipped'])
                        return outcome
                    if not scratch:
                        raise ValueError('Select exact Project caches entries from the project inventory.')
                    return self.delete_command_storage(directory, selections, cancelled)
                if action == 'storage_retention':
                    # Retention with no triggering run: a preview by default, applied only when asked.
                    latest = values.get('latest') is True
                    if values.get('apply') is True:
                        return command_storage.sweep(self, directory, cancelled, latest=latest)
                    return dict(status='preview',
                                entries=command_storage.preview(self, directory, cancelled, latest=latest))
                return command_storage.maintain(self, directory, values.get('run'), cancelled)
            from .command_project import call
            return call(self.root, descriptor, action, values, cancelled, output_root=self.results_directory,
                        profile=self.registry.path.parent / row['name'] / 'profile.json')
        interpreter = descriptor['interpreter']
        if isinstance(interpreter, dict):
            interpreter = interpreter[sys.platform]
        python = self.root / interpreter
        script = self.root / descriptor['bridge']
        interpreter_options = []
        if not python.is_file():
            bootstrap = action in {'tooling_status', 'tooling_update'} and self.supports_action(action)
            if not bootstrap:
                raise ValueError('Project interpreter is missing; set up its own environment before running.')
            # A declared stdlib bootstrap can inspect/create its own missing venv.
            # Never search PATH or use this host environment as an install target.
            python = Path(sys.executable or '')
            if getattr(sys, 'frozen', False) or not python.is_absolute() or not python.is_file():
                raise ValueError('A running Python interpreter is unavailable for project bootstrap. Follow the project setup guide.')
            interpreter_options = ['-I', '-B']
        if not script.is_file():
            raise ValueError('Adapter bridge is missing; initialize the project dependencies.')
        environment = dict(os.environ)
        for key in ('PYTHONPATH', 'PYTHONHOME'):
            environment.pop(key, None)
        environment['BUILD_MANAGER_DEPENDENCIES'] = 'project'
        # Manager helpers such as AppleSimulators label what they create with these.
        from .simulator_ledger import PROJECT_ENVIRONMENT, PROJECT_ID_ENVIRONMENT
        environment[PROJECT_ID_ENVIRONMENT] = descriptor['project_id']
        environment[PROJECT_ENVIRONMENT] = descriptor['name']
        from .settings import SettingsStore
        account_defaults = SettingsStore(self.registry.directory).account_defaults(
            descriptor['project_id'], descriptor.get('account_fields', {}))
        request = dict(schema=1, action=action, values=values, account_defaults=account_defaults,
            settings_profile=str(self.registry.path.parent / row['name'] / 'profile.json'))
        if preparing and 'apple_signing' in descriptor:
            from .apple_signing import build_values, run_choice, run_devices
            # The project's builder signs with these and verifies the result itself. Only the
            # devices this run installs to must be in the profile, not every connected one.
            request['apple_signing'] = build_values(descriptor, request['settings_profile'],
                                                    devices=run_devices(descriptor, values),
                                                    **run_choice(descriptor, values.get('operation'),
                                                                 values.get('run_overrides')))
        from .registry import project_tools_directory
        request['tools_directory'] = str(project_tools_directory(descriptor['project_id']))
        if preparing and 'results_layout' in row:
            request['results_directory'] = str(checked_writer(self.root, self.results_directory))
        if action == 'retained_delivery_plan' and isinstance(values.get('run_directory'), str):
            # The adapter may accept a run that only missed a delivery: its build steps passed.
            from .retained_delivery import saved_run
            facts = saved_run(values['run_directory'])
            if facts is not None:
                request['saved_run'] = facts
        # Bootstrap repair must resolve the project's declared dependency itself.
        # The GUI's running checkout is unrelated to that installation authority.
        if action not in {'tooling_status', 'tooling_update'}:
            request['manager_checkout'] = str(self.runner_directory)
        if preparing or action in {'run_storage_maintenance', 'storage_inventory', 'delete_storage'}:
            # Adapters that run Manager helpers use this instead of guessing a venv.
            request['manager_python'] = self.interpreter if not getattr(sys, 'frozen', False) else None
        if action in {'run_storage_maintenance', 'storage_inventory', 'delete_storage'}:
            request['results_directory'] = str(checked_writer(self.root, self.results_directory))
        payload = json.dumps(request)
        from .credentials import reject_secrets
        reject_secrets(values)
        if cancelled():
            raise ValueError('Project request cancelled.')
        from .bridge_process import run
        process = run([str(python), *interpreter_options, str(script)], payload,
                      cwd=self.root, env=environment, timeout=timeout, cancelled=cancelled)
        stdout, stderr = process.stdout, process.stderr
        redact = Redactor(environment.get(name) for name in ('GH_TOKEN','GITHUB_TOKEN','FIREBASE_TOKEN'))
        context = f"{descriptor['name']} adapter action {action!r} ({script})"
        if process.returncode:
            if action == 'storage_inventory' and process.returncode == 1:
                from .locking import WORKSPACE_BUSY_MESSAGE, WorkspaceBusy
                # API-1 adapters may return lock contention as a diagnostic on stderr.
                if stderr.rstrip().splitlines()[-1:] == [WORKSPACE_BUSY_MESSAGE]:
                    raise WorkspaceBusy(WORKSPACE_BUSY_MESSAGE)
            raise ValueError(redact(f'{context} exited with code {process.returncode}: '
                                    + (stderr[-3000:] or 'No diagnostic output.')))
        try:
            data = json.loads(stdout)
        except ValueError as error:
            # Do not echo stdout: it can contain private settings. Diagnostics
            # belong on stderr; stdout must contain one protocol object.
            raise ValueError(f'{context} returned invalid JSON. '
                             'Write diagnostics to stderr and one schema-1 response to stdout.') from error
        if not isinstance(data, dict) or data.get('schema') != 1 or 'result' not in data:
            raise ValueError(f'{context} returned an unsupported adapter response. '
                             'Expected an object with schema=1 and result.')
        return data['result']

    def submodule_update(self, revision):
        """Update the submodules Project settings tick, holding the checkout's lock while the caller captures.

        A context manager yielding the outcome for ``plan.adapter['submodule_sync']``, or None
        when no submodule is ticked. See ``submodule_sync``.
        """
        from .submodule_sync import preparing
        return preparing(self.root, self.settings_profile_path(), revision=revision or 'working-tree',
                         cancelled=getattr(self, '_request_cancelled', lambda: False))

    def make_plan(self, operation, target, backend, *, update_submodules=True, **values):
        """Prepare a validated Plan for an operation, target and backend, stamped with its identity.

        Unsupported combinations or suites raise ValueError. Submodules ticked in Project settings
        are updated and committed first, unless ``update_submodules`` is False (a check that runs
        nothing). A Manager-served test route builds the plan without the adapter. Declared test
        gates are added, and a fresh command workspace is removed if that fails. Command projects
        with storage record the preparation.
        """
        platform = target  # API-1 adapter requests use the target key.
        self.normalize_run_overrides(values)
        if operation not in self.operations_for(platform) or platform not in self.platforms or backend not in self.backend_options(platform, operation):
            raise ValueError('Unsupported project operation, platform or backend.')
        suite = values.get('suite')
        if suite and not any(row['id'] == suite and platform in row['platforms']
                             and operation in row['operations'] for row in self.test_suites):
            raise ValueError(self._unsupported_suite(suite, operation, platform))
        if not update_submodules:
            return self._make_plan(operation, platform, backend, None, values)
        with self.submodule_update(values.get('revision')) as updated:
            return self._make_plan(operation, platform, backend, updated, values)

    def _make_plan(self, operation, platform, backend, updated, values):
        suite = values.get('suite')
        from dataclasses import replace
        from . import test_route
        gates = None
        if test_route.serves(self.descriptor, operation, platform):
            # The Manager serves the declared test route itself; no adapter is called.
            plan = test_route.test_plan(self, operation, platform, backend, values,
                                        getattr(self, '_request_cancelled', lambda: False))
        else:
            plan = Plan.from_data(self.call('plan', operation=operation, target=platform, backend=backend, timeout=600, **values))
            if test_route.gates(self.descriptor, operation):
                try:
                    plan, gates = self._with_test_gates(plan)
                except BaseException:
                    if 'commands' in self.descriptor:
                        # The command workspace is fresh and has no storage receipt yet.
                        import shutil
                        shutil.rmtree(plan.workspace, ignore_errors=True)
                    raise
        identity = dict(api=1, project_id=self.descriptor['project_id'],
                        descriptor_sha256=self.row['descriptor'], checkout=str(self.root), platform=platform)
        if suite:
            identity['test_suite'] = suite
        if gates:
            identity['test_gates'] = gates
        if updated:
            identity['submodule_sync'] = updated
        if moved := moved_submodules(self.root, plan.source):
            identity['moved_submodules'] = moved
        if self.descriptor.get('host_tools'):
            identity['host_tools'] = list(self.descriptor['host_tools'])
        if self.descriptor.get('priority'):
            identity['priority'] = self.descriptor['priority']
        if self.descriptor.get('work_limits'):
            identity['work_limits'] = dict(self.descriptor['work_limits'])
        from .scheduler import classify
        plan, sources = classify(plan, self.descriptor.get('work_classes'))
        if sources:
            identity['work_class_sources'] = sources
        plan = replace(plan, adapter=identity)
        if 'commands' in self.descriptor and 'command_storage' in self.descriptor:
            from .command_storage import record_preparation
            record_preparation(self, plan)
        return plan

    def settings_view(self):
        """Return the project's settings rows, allowing the adapter up to 300 seconds."""
        return self.load_settings(timeout=300)

    def _unsupported_suite(self, suite, operation, platform):
        """Explain a refused suite: what the descriptor declares, and for which operation and platform."""
        from . import test_route
        if not self.test_suites:
            text = (f'Test suite {suite!r} is not available: this project\'s descriptor declares no '
                    'test_suites. Declare the suite under test_suites with its operations and platforms, '
                    'or omit the suite to run the full declared tests.')
        else:
            matching = [row['id'] for row in self.test_suites
                        if platform in row['platforms'] and operation in row['operations']]
            declared = next((row for row in self.test_suites if row['id'] == suite), None)
            if declared is None:
                text = f'Test suite {suite!r} is not declared in this project\'s test_suites.'
            else:
                text = (f'Test suite {suite!r} is declared for ' + ', '.join(declared['operations']) + ' on '
                        + ', '.join(declared['platforms']) + f', not {operation} on {platform}.')
            text += (f' Suites for {operation} on {platform}: ' + ', '.join(matching) + '.' if matching else
                     f' No declared suite covers {operation} on {platform}; declared suites: '
                     + ', '.join(row['id'] for row in self.test_suites) + '.')
        if test_route.serves(self.descriptor, operation, platform):
            text += ' Suites in build-tests.json are selectable only once test_suites declares them.'
        return text

    def make_journey(self, goal, platforms, destinations, **options):
        """Prepare a validated journey Plan for a goal across platforms and destinations.

        Each platform's backend must be available, and the plan must match the intent and this
        project. Submodules ticked in Project settings are updated and committed before the adapter
        captures. Declared journey test gates are added before the adapter identity is stamped.
        """
        from .journeys import build_journey_intent
        self.normalize_run_overrides(options)
        backends = options.pop('backends', None)
        intent = build_journey_intent(self.journey_capability, goal, platforms, destinations, backends=backends)
        for platform in platforms:
            row = self.journey_capability['platforms'][platform]
            backend = (backends or {}).get(platform, row['backend'])
            if backend not in self.backend_options(platform, row['operation']):
                raise ValueError(platform + ': configured execution host is unavailable. Open test-machine setup.')
        with self.submodule_update(options.get('revision')) as updated:
            return self._make_journey(intent, updated, options)

    def _make_journey(self, intent, updated, options):
        from dataclasses import replace
        from .journeys import validate_plan
        plan = Plan.from_data(self.call('journey_plan', intent=intent, timeout=600, **options))
        validate_plan(plan, intent)
        if plan.project != self.descriptor['name']:
            raise ValueError('Prepared journey belongs to a different project.')
        identity = dict(api=1, project_id=self.descriptor['project_id'],
                        descriptor_sha256=self.row['descriptor'], checkout=str(self.root))
        if (self.descriptor.get('test_route') or {}).get('journeys'):
            plan, identity['test_gates'] = self._with_test_gates(plan)
            validate_plan(plan, intent)
        if updated:
            identity['submodule_sync'] = updated
        if moved := moved_submodules(self.root, plan.source):
            identity['moved_submodules'] = moved
        if self.descriptor.get('host_tools'):
            identity['host_tools'] = list(self.descriptor['host_tools'])
        if self.descriptor.get('priority'):
            identity['priority'] = self.descriptor['priority']
        if self.descriptor.get('work_limits'):
            identity['work_limits'] = dict(self.descriptor['work_limits'])
        from .scheduler import classify
        plan, sources = classify(plan, self.descriptor.get('work_classes'))
        if sources:
            identity['work_class_sources'] = sources
        plan = replace(plan, adapter=identity)
        if 'commands' in self.descriptor and 'command_storage' in self.descriptor:
            from .command_storage import record_preparation
            record_preparation(self, plan)
        return plan

    def _with_test_gates(self, plan):
        from .test_route import with_gates
        return with_gates(self, plan, getattr(self, '_request_cancelled', lambda: False))

    def normalize_run_overrides(self, options):
        """Validate options['run_overrides'] in place against the declared run fields."""
        if 'run_overrides' in options:
            from .run_fields import applied_values, validate_overrides
            options['run_overrides'] = applied_values(
                self.run_fields, validate_overrides(self.run_fields, options['run_overrides']))

    def retained_delivery_plan(self, run_directory, destinations, run_overrides=None):
        """Prepare delivery of a saved run to destinations, asking the adapter for its plan."""
        from .retained_delivery import prepare
        return prepare(self, run_directory, destinations, run_overrides,
            request=lambda **values: self.call('retained_delivery_plan', timeout=600, **values))

    def run_defaults(self, *, cancelled=lambda: False):
        """Return run-field defaults, from the adapter for dynamic inputs or else from settings."""
        from .apple_signing import ICLOUD, run_defaults
        signing = (run_defaults(self.descriptor, self.settings_profile_path())
                   if any(field['id'] == ICLOUD for field in self.run_fields) else {})
        if self.descriptor.get('dynamic_run_inputs') is True:
            return dict(self.call('run_defaults', cancelled=cancelled, timeout=30), **signing)
        rows = self.load_settings(cancelled=cancelled)
        return {**{field['id']: rows[field['id']]['value'] for field in self.run_fields if field['id'] in rows}, **signing}

    def run_choices(self, *, cancelled=lambda: False):
        """Return the adapter's choices for multiselect run fields, or {} when there are none.

        Recipient fields are merged with the Manager's device catalog.
        """
        if not any(row.get('kind') == 'multiselect' for row in self.run_fields):
            return {}
        from .device_catalog import recipient_platforms_by_field, merge_recipient_choices
        rows = self.call('run_choices', cancelled=cancelled, timeout=30)
        fields = recipient_platforms_by_field(self.descriptor)
        return merge_recipient_choices(self.registry.directory, fields, rows) if fields else rows

    def set_app_version(self, value):
        """Explicit tracked-source edit; version policy stays with the adapter."""
        if not isinstance(value, str) or not value or len(value) > 100:
            raise ValueError('Supply a project app version.')
        return self.call('set_app_version', version=value, timeout=30)

    def store_settings(self, values, *, resets=(), cancelled=lambda: False):
        """Save settings changes through save_settings, passing resets only when there are some."""
        if resets:
            return self.save_settings(values, resets=resets, cancelled=cancelled)
        return self.save_settings(values, cancelled=cancelled)

    def load_settings(self, *, cancelled=lambda: False, timeout=30):
        """Return the adapter's settings rows plus read-only rows for unimplemented distribution."""
        from .apple_signing import rows as apple_rows
        from .providers import unimplemented_distribution_rows
        from .submodule_sync import rows as submodule_rows
        return dict(self.call('settings', cancelled=cancelled, timeout=timeout), **unimplemented_distribution_rows(self.platforms),
                    **apple_rows(self.descriptor, self.settings_profile_path()),
                    **submodule_rows(self.root, self.settings_profile_path()))

    def settings_profile_path(self):
        """The project's private settings file, shared by adapters and Manager-owned sections."""
        return self.registry.path.parent / self.row['name'] / 'profile.json'

    def save_settings(self, values, *, resets=(), cancelled=lambda: False):
        """Validate changes and resets against the declared settings, then ask the adapter to save.

        Secret-shaped values are rejected before any adapter call.
        """
        from .credentials import reject_secrets, validate_settings_changes
        from .settings import validate_settings_resets
        reject_secrets(values)
        # Validate against the declared schema before invoking the writer.
        rows = self.load_settings(cancelled=cancelled)
        validate_settings_changes(rows, values, self.root)
        validate_settings_resets(rows, values, resets)
        # The Manager owns the Apple signing section; the adapter never sees it.
        from .apple_signing import PREFIX, save as save_apple
        apple = {name: value for name, value in values.items() if name.startswith(PREFIX)}
        apple_resets = [name for name in resets if name.startswith(PREFIX)]
        values = {name: value for name, value in values.items() if name not in apple}
        resets = [name for name in resets if name not in apple_resets]
        save_apple(self.descriptor, self.settings_profile_path(), apple, apple_resets)
        # So is the Submodules section, which reads the checkout's .gitmodules.
        from .submodule_sync import PREFIX as SUBMODULES, save as save_submodules
        own = {name: value for name, value in values.items() if name.startswith(SUBMODULES)}
        own_resets = [name for name in resets if name.startswith(SUBMODULES)]
        values = {name: value for name, value in values.items() if name not in own}
        resets = [name for name in resets if name not in own_resets]
        save_submodules(self.root, self.settings_profile_path(), own, own_resets)
        if not values and not resets and (apple or apple_resets or own or own_resets):
            return {}
        request = {'changes': values}
        if resets:
            request['resets'] = list(resets)
        return self.call('save_settings', cancelled=cancelled, timeout=30, **request)

    def verification_plan(self):
        """Return the adapter's verification Plan."""
        return Plan.from_data(self.call('verification'))
