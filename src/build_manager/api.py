# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Headless automation API. Project policy remains in isolated adapter processes."""
from collections import Counter
import json
from pathlib import Path
from uuid import UUID
from threading import Event

from .digests import digest_scope
from .executor import Executor
from .history import load_run, read_report, recent_runs
from .models import Plan
from .locking import workspace_lock
from .preparation import WorkflowSelection, integrated_preset_backends, preparation_request
from .registry import Registry
from .workflows import EXTERNAL, transitive_dependency_ids, approve, recover_phase_records

API_VERSION = 1


# Private settings the Manager owns itself, which no adapter row declares: Apple signing,
# delivery recipients and the settings file's own row.
MANAGER_SETTING_PREFIXES = ('apple.', 'devices.', 'config.')

class ManagerAPI:
    """One facade over the registry and project adapters for scripts and the CLI.

    ``registry`` is an explicit private configuration directory, or None for the
    default. Methods that take ``project`` use the selected registration when it is None.
    """

    def __init__(self, registry=None):
        self.registry = Registry(registry)

    def _project(self, project):
        from .bridge import ProjectBridge
        return ProjectBridge(self.registry, project)

    def capabilities(self, project=None):
        """Discover host-specific choices without running project code."""
        bridge = self._project(project)
        return dict(project=bridge.key, registration=bridge.row,
                    descriptor=bridge.descriptor,
                    targets={target: {operation: list(bridge.backend_options(target, operation))
                        for operation in bridge.operations_for(target)} for target in bridge.platforms},
                    journey=bridge.journey_capability)

    def inputs(self, project=None):
        """Explicitly query the adapter for dynamic non-secret input choices."""
        bridge = self._project(project)
        return dict(fields=bridge.run_fields, defaults=bridge.run_defaults(), choices=bridge.run_choices())

    def tooling_status(self, project=None):
        """Read project-owned bootstrap readiness without loading its normal adapter."""
        return self._project(project).tooling_status()

    def update_tooling(self, project=None, *, confirmed=False):
        """Explicitly invoke the project's declared dependency repair policy."""
        if confirmed is not True:
            raise ValueError('Project tooling update requires explicit confirmation.')
        return self._project(project).update_tooling(confirmed=confirmed)

    def set_app_version(self, value, project=None):
        """Ask the trusted adapter to edit its tracked app version."""
        return self._project(project).set_app_version(value)

    def prepare_plan(self, operation, target, backend, *, project=None, **values):
        """Return a Plan for one declared operation; the adapter validates ``values``."""
        return self._project(project).make_plan(operation, target, backend, **values)

    def prepare_journey(self, goal, platforms, destinations, *, project=None, **values):
        """Return a combined validate/deliver Plan across platforms and destinations."""
        return self._project(project).make_journey(goal, platforms, destinations, **values)

    def presets(self, project=None):
        """Return the registration's saved presets; projects do not declare presets.

        ``devices`` lists, for each preset, the devices it delivers to with their catalog names
        (an ID missing from the catalog has name None).
        """
        from .device_catalog import device_names, recipient_platforms_by_field
        from .run_fields import parse_multiselect_ids
        bridge = self._project(project)
        saved = bridge.row.get('presets', {})
        names = device_names(self.registry.directory)
        recipients = recipient_platforms_by_field(bridge.descriptor)
        devices = {}
        for name, choices in saved.items():
            rows = []
            for field, value in (choices.get('run_overrides') or {}).items():
                try:
                    ids = parse_multiselect_ids(value)
                except (TypeError, ValueError):
                    continue
                if field in recipients or any(key in names for key in ids):
                    rows += [dict(field=field, platform=recipients.get(field), id=key, name=names.get(key))
                             for key in ids]
            devices[name] = rows
        return dict(project=bridge.key, saved=saved, devices=devices)

    def save_preset(self, name, choices, *, project=None, replace=False):
        """Save validated choices as a private preset; replacing one needs ``replace=True``."""
        bridge = self._project(project)
        if name in bridge.row.get('presets', {}) and not replace:
            raise ValueError('Preset already exists; use explicit replacement after review.')
        self.registry.save_preset(bridge.key, name, choices)
        return dict(project=bridge.key, preset=name.strip(), choices=choices)

    def prepare_preset(self, name, *, project=None, run_overrides=None, exclude_destinations=None):
        """Prepare a Plan from a saved preset, with per-run inputs and exclusions."""
        bridge = self._project(project)
        saved = bridge.row.get('presets', {})
        if name not in saved:
            raise ValueError('Unknown project preset: ' + name)
        choices = saved[name]
        self.registry.validate_selections(choices)
        if exclude_destinations:
            if choices.get('goal') != 'deliver':
                raise ValueError('Destination exclusions require a delivery preset.')
            if (not isinstance(exclude_destinations, (list, tuple))
                    or any(not isinstance(value, str) for value in exclude_destinations)
                    or set(exclude_destinations) - set(choices.get('selected_destinations', []))):
                raise ValueError('Exclude only destinations selected by this preset.')
            remaining = [value for value in choices.get('selected_destinations', []) if value not in exclude_destinations]
            choices = dict(choices, selected_destinations=remaining)
            if not remaining:
                # Excluding every destination keeps the preset's platform checks: validation only.
                if not choices.get('selected_platforms'):
                    raise ValueError('Excluding every destination leaves no platform validation: '
                                     'this preset selects no test platforms.')
                delivery_only = {row['id'] for row in bridge.run_fields
                                 if row.get('destinations') and not row.get('workflow_option')}
                choices = dict(choices, goal='validate', run_overrides={
                    key: value for key, value in choices.get('run_overrides', {}).items() if key not in delivery_only})
        inputs = dict(choices.get('run_overrides', {}))
        # A preset also remembers the signing inputs of work it isn't set to do.
        from .apple_signing import ICLOUD, SIGNED
        for row in getattr(bridge, 'run_fields', ()):
            if row['id'] not in (SIGNED, ICLOUD):
                continue
            if choices.get('goal', 'advanced') != 'advanced' or choices.get('operation') not in row['operations']:
                inputs.pop(row['id'], None)
        if run_overrides is not None:
            from .run_fields import validate_overrides
            inputs.update(validate_overrides(bridge.run_fields, run_overrides))
        choices = dict(choices, run_overrides=inputs)
        goal = choices.get('goal', 'advanced')
        if goal in ('validate', 'deliver'):
            requested = choices.get('platform_backends', {})
            resolved = integrated_preset_backends(bridge, choices.get('selected_platforms', []), requested)
            choices['platform_backends'] = resolved if requested else {}
            return preparation_request(WorkflowSelection.from_choices(choices), integrated=True).prepare(bridge)
        if goal != 'advanced':
            raise ValueError('Unknown preset goal.')
        run_options = choices.get('run_options', {})
        if set(run_options) - set(bridge.run_options):
            raise ValueError('Preset contains unknown project run options.')
        if any(key not in choices for key in ('operation', 'platform', 'backend')):
            raise ValueError('Advanced presets need operation, platform and backend.')
        return preparation_request(WorkflowSelection.from_choices(choices)).prepare(bridge)

    def storage_inventory(self, project=None):
        """List only adapter-declared generated outputs, including active/pinned holds."""
        return self._project(project).call('storage_inventory', timeout=600)

    def apple_signing_settings(self, *, team=None, style=None, project=None, resets=()):
        """The general Apple signing team and style, set when given, and what each project uses.

        Without ``project``: ``team=''`` clears the general team, and projects' own values are
        never changed. With ``project``: ``team`` sets that project's own team, and ``resets``
        (``team``, ``profile``) drop its own values so it inherits the general setting again.
        Each row says whether a project's team is its own, inherited from the general setting,
        or missing.
        """
        from . import apple_signing
        if project is not None:
            if style is not None:
                raise ValueError('A project chooses Automatic or a profile UUID in Project settings; '
                                 '--style is the general setting.')
            bridge = self._project(project)
            if not apple_signing.spec(bridge.descriptor):
                raise ValueError(bridge.row['name'] + ' declares no apple_signing.')
            unknown = set(resets) - {'team', 'profile'}
            if unknown:
                raise ValueError('Reset team or profile, not ' + ', '.join(sorted(unknown)) + '.')
            if team and 'team' in resets:
                raise ValueError('Set the team or reset it, not both.')
            apple_signing.save(bridge.descriptor, bridge.settings_profile_path(),
                               {'apple.team': team} if team else {}, ['apple.' + name for name in resets])
        elif resets:
            raise ValueError('Resetting a team or profile needs --project.')
        values = (apple_signing.save_general(team=team, style=style)
                  if project is None and (team is not None or style is not None) else apple_signing.general())
        rows = [{key: value for key, value in row.items() if key != 'profile_path'}
                for row in apple_signing.project_rows(self.registry, values)]
        return dict(general=dict(team=values.get('apple.team', ''), style=values.get('apple.profile', '')),
                    path=str(apple_signing.general_path()), projects=rows)

    def submodule_settings(self, project=None, *, update=(), no_update=(), branches=None, reset_branches=()):
        """The project's submodules and whether each is updated before plans; change them when asked.

        ``update`` and ``no_update`` tick or untick submodules by path, ``branches`` maps a path to
        the branch it follows and ``reset_branches`` makes it follow its default again. The values
        go to the registration's private settings file; no project code runs.
        """
        from . import submodule_sync
        bridge = self._project(project)
        path = bridge.settings_profile_path()
        if update or no_update or branches or reset_branches:
            rows = submodule_sync.configure(bridge.root, path, update=update, no_update=no_update,
                                            branches=branches, reset_branches=reset_branches)
        else:
            rows = submodule_sync.choices(bridge.root, path)
        return dict(project=bridge.row['name'], checkout=str(bridge.root), profile=str(path), submodules=rows)

    def retire_settings(self, project=None, keys=(), *, apply=False):
        """Keys in a project's private settings file that nothing declares any more; retire them.

        A key is stale when neither the adapter's settings nor the Manager's own sections
        (``MANAGER_SETTING_PREFIXES``) declare it. Without ``apply`` this only lists them. With it,
        the named ``keys`` (all stale ones when none are named) are removed, after their values are
        written to a receipt beside the file (``retired-settings/<time>.json``), so nothing is lost.
        A key that is declared or absent is refused.
        """
        import datetime
        import json
        from .profiles import save_json
        bridge = self._project(project)
        path = bridge.settings_profile_path()
        data = json.loads(path.read_text()) if path.is_file() else {}
        saved = data.get('values', {}) if isinstance(data.get('values'), dict) else {}
        declared = set(bridge.load_settings())
        stale = sorted(name for name in saved if name not in declared
                       and not name.startswith(MANAGER_SETTING_PREFIXES))
        chosen = list(dict.fromkeys(keys)) or stale
        refused = [name for name in chosen if name not in stale]
        if refused:
            raise ValueError('Not stale, so not retired: ' + ', '.join(refused) + '. Only keys in the settings file '
                             'that nothing declares can be retired; reset declared ones in Project settings.')
        result = dict(project=bridge.row['name'], profile=str(path), stale=stale, retired=[], receipt='')
        if apply and chosen:
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            receipt = path.parent / 'retired-settings' / f'{stamp}.json'
            save_json(receipt, dict(schema=1, profile=str(path), retired={name: saved[name] for name in chosen}))
            save_json(path, dict(data, values={name: value for name, value in saved.items() if name not in chosen}))
            result.update(retired=chosen, receipt=str(receipt),
                          stale=[name for name in stale if name not in chosen])
        return result

    def storage_retention(self, project=None, *, apply=False, confirmed=False, latest=False):
        """Preview what command-storage retention removes now, or apply it with ``confirmed=True``.

        Applying runs the same rules as the sweep after a run, with no run triggering it.
        ``latest`` keeps only each operation's newest completed run, whatever the project's limits.
        """
        bridge = self._project(project)
        if not bridge.supports_action('storage_retention'):
            raise ValueError('This project declares no command_storage, so it has no retention to preview.')
        if apply and not confirmed:
            raise ValueError('Review the retention preview, then confirm applying it.')
        options = dict(latest=True) if latest else {}
        return bridge.call('storage_retention', timeout=3600, apply=bool(apply), **options)

    def prepare_retained_delivery(self, run_directory, destinations, *, project=None, run_overrides=None):
        """Prepare a fresh project-owned delivery from verified retained inputs."""
        return self._project(project).retained_delivery_plan(run_directory, destinations, run_overrides)

    def retire_workflow(self, name, *, project=None, confirmed=False):
        """Deprecated alias of :meth:`retire_run`, kept for existing callers."""
        return self.retire_run(name, project=project, confirmed=confirmed)

    def cancel_run(self, output, *, expected_identity=None, confirmed=False, expected_attempt=None):
        """Request cooperative cancellation; completion remains in the saved result."""
        from .cancellation import request_cancellation
        return request_cancellation(output, expected_identity=expected_identity,
            confirmed=confirmed, expected_attempt=expected_attempt)

    def retire_run(self, run_name, *, project=None, confirmed=False, interrupted=False):
        """Retire one retained run and release its holds; requires ``confirmed=True``.

        ``interrupted`` also settles a run still recorded as running whose controller is gone.
        """
        from .run_retirement import retire_project_run
        return retire_project_run(self._project(project), run_name, confirmed=confirmed, interrupted=interrupted)

    def storage_maintenance(self, plan, *, output=None):
        """Invoke the declared policy of a trusted registration whose current adapter made this plan."""
        from .bridge import ProjectBridge
        if not plan.adapter:
            return dict(status='unavailable')
        for key, row in self.registry.read()['projects'].items():
            if row['root'] != plan.adapter.get('checkout'):
                continue
            bridge = ProjectBridge(self.registry, key)
            if (bridge.row['root'] != plan.adapter.get('checkout')
                    or bridge.row['descriptor'] != plan.adapter.get('descriptor_sha256')
                    or bridge.row['project_id'] != plan.adapter.get('project_id')):
                raise ValueError('Storage maintenance requires the original trusted adapter identity. '
                    'The current adapter differs from this saved plan; review the original checkout '
                    'or prepare a fresh plan. Refreshing registration cannot authorize a changed adapter for an old plan.')
            # Trust covers later descriptor edits, as it does for runs. The check above
            # still binds this plan to the adapter that is current now.
            if row.get('trusted') is not True or row['project_id'] != plan.adapter.get('project_id'):
                raise ValueError('Storage maintenance requires the original trusted adapter identity. '
                    'The saved registration differs from the current adapter. Review it with '
                    f'build-manager inspect {key}; if it matches the original plan, explicitly record it with '
                    f'build-manager trust {key} using the same --registry configuration. '
                    'No trust was changed and no maintenance was started.')
            if output is not None and bridge.supports_action('run_storage_maintenance'):
                run = dict(plan_identity=plan.identity, workspace=plan.workspace,
                           output=str(Path(output).resolve()))
                return bridge.call('run_storage_maintenance', timeout=600, run=run)
            if bridge.supports_action('storage_maintenance'):
                return bridge.call('storage_maintenance', timeout=600)
            return dict(status='unavailable', message=maintenance_hint(bridge.descriptor))
        return dict(status='unavailable')

    def delete_storage(self, selections, *, project=None, confirmed=False):
        """Delete reviewed adapter-declared outputs: ``{group: [direct output name, ...]}``."""
        if not confirmed:
            raise ValueError('Explicit storage deletion requires --confirm after reviewing inventory.')
        if (not isinstance(selections, dict) or not selections
                or any(not isinstance(group, str) or not group or not isinstance(names, list)
                       or not names or any(not isinstance(name, str) or not name for name in names)
                       for group, names in selections.items())):
            raise ValueError('Select declared storage groups and direct output names.')
        return self._project(project).call('delete_storage', selections=selections, timeout=600)

    def simulators(self):
        """The simulator ledger, every simulator's owner and the shared pool's leases; never runs simctl."""
        from .simulator_ledger import SimulatorLedger, inventory
        from .simulator_pool import pool_status
        records = SimulatorLedger().records()
        return dict(records=records, simulators=inventory(records), leases=pool_status())

    def lease_simulator(self, command, *, project=None, device_type=None, runtime=None, family='iphone',
                        fresh=False, purpose=None, timeout=None, hold=False, stdin=None, stdout=None):
        """Run ``command`` on a shared simulator the Manager lends, then reset the simulator.

        The command gets the device in BUILD_MANAGER_SIMULATOR_UDID (and _NAME,
        _DEVICE_TYPE, _RUNTIME) and wherever an argument contains ``{udid}``.
        With ``hold`` and no command, the lease is written to ``stdout`` as one JSON
        line and held until ``stdin`` reaches end of file, so a borrower that keeps
        the pipe open uses the device in its own process; its exit closes the pipe.
        Without ``project`` the lease is attributed from BUILD_MANAGER_PROJECT_ID.
        """
        import os
        import subprocess
        import sys
        from .apple_simulators import AppleSimulators
        from .simulator_pool import DEFAULT_TIMEOUT
        import json
        command = list(command)
        if command[:1] == ['--']:
            command = command[1:]
        if hold and command:
            raise ValueError('Either hold the lease or name a command, not both.')
        if not command and not hold:
            raise ValueError('Name the command to run on the leased simulator after --, or pass --hold.')
        project_id, label = self._simulator_owner(project) if project else (None, None)
        client = AppleSimulators(project_id=project_id, project=label)
        with client.lease(device_type, runtime, family=family, fresh=fresh, purpose=purpose,
                          timeout=DEFAULT_TIMEOUT if timeout is None else timeout,
                          wait=lambda message: print(message, file=sys.stderr, flush=True)) as lease:
            if hold:
                output = stdout or sys.stdout
                output.write(json.dumps(dict(udid=lease.udid, name=lease.name, device_type=lease.device_type,
                                             runtime=lease.runtime, erased=lease.erased)) + '\n')
                output.flush()
                for _ in stdin or sys.stdin:  # anything written is ignored; end of file releases
                    pass
                code = 0
            else:
                argv = [part.replace('{udid}', lease.udid) for part in command]
                code = subprocess.run(argv, env=dict(os.environ, **lease.environment()), check=False).returncode
        return dict(status='passed' if code == 0 else 'failed', exit_code=code, udid=lease.udid, name=lease.name,
                    device_type=lease.device_type, runtime=lease.runtime, erased=lease.erased)

    def _simulator_owner(self, project):
        if not project:
            raise ValueError('Name the project that owns this simulator with --project.')
        _, descriptor = self.registry.resolve(self.registry.project_key(project))
        return descriptor['project_id'], descriptor['name']

    def create_simulator(self, name, device_type, runtime, *, project, purpose=None):
        """Create a simulator recorded in the ledger for ``project``; return its UDID and owner."""
        from .apple_simulators import AppleSimulators
        project_id, label = self._simulator_owner(project)
        udid = AppleSimulators(project_id=project_id, project=label).create(name, device_type, runtime, purpose=purpose)
        return dict(udid=udid, name=name, project_id=project_id, project=label)

    def adopt_simulator(self, udid, *, project, purpose='adopted'):
        """Record an existing unowned simulator as ``project``'s; Xcode defaults and recorded ones are refused."""
        from .simulator_ledger import SimulatorLedger, inventory
        project_id, label = self._simulator_owner(project)
        ledger = SimulatorLedger()
        rows = [row for row in inventory(ledger.records()) if row['udid'] == str(UUID(udid)).upper()]
        if not rows:
            raise ValueError('No simulator with that UDID exists in the default device set.')
        if rows[0]['owner'] != 'unowned':
            raise ValueError(f"That simulator is already {rows[0]['owner'].replace('-', ' ')}; it cannot be adopted.")
        ledger.adopt(rows[0]['udid'], project_id=project_id, project=label, purpose=purpose, name=rows[0]['name'])
        return dict(udid=rows[0]['udid'], name=rows[0]['name'], project_id=project_id, project=label)

    def delete_simulator(self, udid, *, name, confirmed=False):
        """Shut down and delete one recorded simulator, then forget its record.

        Only simulators in the ledger can be deleted, and ``name`` must match the
        device, so Xcode defaults and unrecorded devices are never touched.
        """
        from .apple_simulators import AppleSimulators
        from .simulator_ledger import SimulatorLedger, owner_index
        if confirmed is not True:
            raise ValueError('Deleting a simulator erases its apps and data; repeat with --confirm.')
        udid = str(UUID(udid)).upper()
        by_udid, _ = owner_index(SimulatorLedger().records())
        if udid not in by_udid:
            raise ValueError('Only simulators recorded in the ledger can be deleted here; adopt it first.')
        if by_udid[udid].get('name') != name:
            raise ValueError('The name does not match the recorded simulator; refusing to delete.')
        from .simulator_pool import pool_status
        if any(str(row.get('udid', '')).upper() == udid and row['state'] == 'active' for row in pool_status()):
            raise ValueError('That shared simulator is lent to a running test; delete it once the lease ends.')
        AppleSimulators().remove(udid, name)
        return dict(udid=udid, name=name, status='deleted')

    def history(self, project=None, limit=20):
        """List up to ``limit`` (1-100) recent saved runs, newest first."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('History limit must be 1–100.')
        bridge = self._project(project)
        from .test_storage import run_listing
        primary, extras, plan_required = run_listing(bridge)
        return dict(directory=str(bridge.results_directory),
                    runs=recent_runs(primary, limit, extra_directories=extras,
                                     plan_required=plan_required) if primary else [])


def plan_info(plan):
    """The identity and serialized data printed for a prepared plan."""
    return dict(identity=plan.identity, plan=plan.data())


def summarize_run_report(report, run_directory):
    """Compact outcome; complete evidence stays in result.json and per-step logs."""
    run_directory = Path(run_directory).resolve()
    phases = []
    for row in report['phases']:
        phase = {key: row[key] for key in ('id', 'status', 'required', 'seconds', 'exit_code', 'log',
                                           'process_cleanup', 'work_class', 'queued_seconds', 'jobs_capped', 'starved',
                                           'slot_wait_seconds', 'idle_seconds')
                 if key in row}
        if row.get('host_load'):
            phase['peak_load'] = row['host_load']['peak']
        for key in ('error', 'cleanup_error', 'reason', 'summary'):
            if key in row:
                phase[key] = str(row[key])[-3000:]
        if 'recovery' in row:
            from .infrastructure_recovery import recovery_summary
            phase['recovery'] = recovery_summary(row['recovery'])
        failures = [case for case in row.get('tests', []) if case['status'] in {'failed', 'error'}]
        if failures:
            phase['failed_tests'] = [{key: str(case[key])[-2000:] for key in
                ('name', 'classname', 'status', 'message')} for case in failures[:20]]
            phase['failed_test_count'] = len(failures)
        phases.append(phase)
    from .continuation_actions import continuation_guidance
    from .pending_installs import summary as pending_summary
    pending, outcome = pending_summary(report, run_directory)
    return dict(status=report['status'], **run_display(report, run_directory, pending),
                project=report.get('project'), operation=report.get('operation'),
                plan_identity=report.get('plan_identity'), seconds=report.get('seconds'),
                error=str(report.get('error', ''))[-3000:], counts=dict(Counter(row['status'] for row in phases)),
                phases=phases, output=str(run_directory),
                report=str(run_directory / 'result.json'), retired=bool(report.get('retirement')),
                storage_maintenance=report.get('storage_maintenance'),
                continuation=continuation_guidance(report, run_directory),
                device_actions=device_actions(report, run_directory),
                # Installs a locked or absent device kept from happening; outcome install_pending
                # when they are all the run fell short by, so a passed build reads as one.
                pending_installs=pending, **({'outcome': outcome} if outcome else {}))


def run_display(report, run_directory, pending=None):
    """{build_passed, display_status, display_note} of a saved run (delivery_steps.display).

    display_status is passed_partial, shown as "Passed*", for a failed run whose build and
    checks passed and that fell short only at its deliveries; status itself stays failed.
    """
    from .delivery_steps import display
    facts = dict(build_passed=report.get('status') == 'passed', display_status=report.get('status'), display_note='')
    try:
        plan = json.loads((Path(run_directory) / 'plan.json').read_text(encoding='utf-8'))
        if isinstance(plan, dict):
            facts = display(plan, report.get('phases', ()), report.get('status'), pending)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return facts


def device_actions(report, run_directory):
    """What a person must do with a device before its install can run, and how to continue after.

    One entry per install step that ended with nothing installed because its
    device was locked or away. ``next_actions`` are exact CLI argv to resume the
    run once the person says the device is unlocked.
    """
    if report.get('retirement') or report.get('status') in {'queued', 'running'}:
        return []
    output = str(Path(run_directory).resolve())
    resume = ['build-manager', 'resume', output, '--confirm']
    if report.get('plan_identity'):
        resume += ['--expect-identity', report['plan_identity']]
    actions = []
    for row in report['phases']:
        notice = row.get('device_notice')
        if row.get('status') != 'failed' or not row.get('not_performed') or not isinstance(notice, dict):
            continue
        actions.append(dict(step=row['id'], device=notice.get('device'), udid=notice.get('udid'),
                            reason=notice.get('reason'), action=notice.get('action'), next_actions=[
            dict(id='resume-after-unlock', label='Retry the install now that the device is unlocked',
                 argv=resume),
            dict(id='resume-and-wait', label='Retry the install and wait up to 10 minutes for the unlock',
                 argv=[*resume, '--device-wait', '600']),
            dict(id='install-pending', label='Install the pending build now, as its own run',
                 argv=['build-manager', 'install-pending', '--device', str(notice.get('udid') or ''), '--confirm'])]))
    return actions


def summarize(report, output):
    """Compatibility entry point for automation clients."""
    return summarize_run_report(report, output)


def read_status(output, *, full=False):
    report = read_report(Path(output) / 'result.json')
    maintenance = read_storage_maintenance(output)
    if maintenance is not None:
        report = dict(report, storage_maintenance=maintenance)
    summary = report if full else summarize_run_report(report, output)
    if report.get('status') in {'running', 'queued', 'failed'}:
        summary = dict(summary, activity=run_activity(report, output))
    return summary


def run_activity(report, output):
    """What the Home list shows for this run: {text, detail, waiting} and, while a step waits for
    an unlock, devices. waiting lists the run's places in the host-wide line, {class, step,
    position, reason, waited_seconds}."""
    from .history import progress
    from .run_activity import describe
    row = dict(status=report['status'], started_at=str(report.get('started_at', '')), **progress(report, output))
    queue = {}
    if report['status'] != 'failed':
        try:
            from .scheduler import queue_snapshot
            queue = queue_snapshot()
        except (OSError, ValueError):
            pass
    text, detail = describe(row, queue)
    ids = {step['id'] for step in row.get('steps', ())}
    waiting = [{key: ticket.get(key) for key in ('class', 'step', 'position', 'reason', 'waited_seconds')}
               for ticket in queue.get('tickets', ()) if ticket.get('project') == row['project'] and ticket.get('step') in ids]
    # Steps waiting for someone to unlock or wake a device: {step, device, action, reason, since}.
    devices = [dict(step=step['id'], **step['device_wait']) for step in row.get('steps', ())
               if isinstance(step.get('device_wait'), dict)]
    return dict(text=text, detail=detail, waiting=waiting, **({'devices': devices} if devices else {}))


def maintenance_hint(descriptor):
    """What a project declares to get storage maintenance after its runs."""
    if 'commands' in descriptor:
        return ('This command project declares no command_storage, so nothing removes its prepared '
                'workspaces after runs. Declare the folders each operation generates in build-project.json, '
                'for example "command_storage": {"generated": {"Build": ["source/build"]}, "keep": 3, '
                '"age_days": 1}. Caches built inside the checkout go in command_caches; see '
                'docs/development/project-integration.md#command-scratch-retention.')
    return ('This adapter declares neither run_storage_maintenance nor storage_maintenance in '
            'adapter_actions, so the Manager runs no storage maintenance after its runs.')


def read_storage_maintenance(output):
    """Bounded diagnostics; cleanup failure never rewrites the workload outcome."""
    import json
    path = Path(output) / 'storage-maintenance.json'
    try:
        if path.is_symlink():
            raise ValueError('Linked cleanup report; inspect the run directory.')
        if not path.exists():
            return None
        with path.open('rb') as stream:
            raw = stream.read(262145)
        if len(raw) > 262144:
            raise ValueError('Cleanup report is too large; inspect the run directory.')
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get('status') not in {'passed', 'failed', 'incomplete', 'unavailable'}:
            raise ValueError('Invalid cleanup report.')
        return value
    except (OSError, ValueError, RecursionError) as error:
        return dict(status='failed', error=str(error))


def review_run(output, *, cancelled=None):
    """Verify retained gates/artifacts and return identities, without executing."""
    cancelled = cancelled or Event()
    with digest_scope():  # Each retained artifact is hashed once per review.
        return _review_run(output, cancelled)


def _review_run(output, cancelled):
    plan, report = load_run(Path(output) / 'result.json')
    recover_phase_records(plan, report, cancelled=cancelled.is_set, preserve_unknown=True)
    pending = {row['id'] for row in report['phases'] if row['status'] == 'awaiting_review'}
    steps = []
    needed = set()
    for phase in plan.phases:
        if phase.id in pending and phase.effect in EXTERNAL:
            approval = approve(plan, phase.id, report, cancelled=cancelled.is_set)
            steps.append(dict(step=approval.step, identity=approval.identity))
            needed.update(transitive_dependency_ids(plan, phase.id))
    artifacts = [dict(step=row['id'], artifacts=row.get('artifacts', []))
                 for row in report['phases'] if row['id'] in needed]
    from .identity import capture_engine_source_identity, engine_review
    change = engine_review(report.get('engine'), capture_engine_source_identity())
    return dict(**plan_info(plan), status=report['status'], approvals=steps,
                prerequisites=artifacts, engine_change=change,
                unresolved_steps=[row['id'] for row in report['phases'] if row['status']=='unknown'])


def run_plan(plan, output, *, confirmed=False, resume=False, approval_identities=None,
             expected_identity=None, cancelled=None, event=None, engine_review=None, retry_failed=True,
             maintenance=None, approve_steps=(), reconcile=None, event_format='snapshot', preset=None):
    """Run a trusted Plan/path; reviewed identities authorize only matching pending steps.

    This call blocks until completion or review. Cancellation is a threading.Event.
    Event callbacks run on executor threads and must be thread safe. The default
    event format is the existing snapshot contract. On resume,
    reconcile(step_id, row) runs under the supervisor lock and must return an
    evidenced receipt with status "passed" or "not-performed". Unknown outcomes
    are retained when no callback is supplied; they are never automatically retried.
    """
    plan = Plan.from_data(plan.data()) if isinstance(plan, Plan) else Plan.load(plan)
    output = Path(output).resolve()
    from .idle_reaper import in_background
    in_background()  # Shut down simulators left idle, at most every few minutes, without waiting.
    if expected_identity is not None and plan.identity != expected_identity:
        raise ValueError('Plan identity changed; inspect the current plan before execution.')
    cancelled = cancelled or Event()
    identities = approval_identities or {}
    if (not isinstance(approve_steps, (list, tuple))
            or any(not isinstance(step, str) or not step for step in approve_steps)
            or len(set(approve_steps)) != len(approve_steps)):
        raise ValueError('Choose distinct named pending steps to approve.')
    if not isinstance(identities, dict) or any(not isinstance(key, str) or not isinstance(value, str)
                                             for key, value in identities.items()):
        raise ValueError('Approval identities must map step IDs to reviewed SHA256 strings.')
    if engine_review is not None and not resume:
        raise ValueError("Engine continuation review requires resume.")
    approvals = []
    both = sorted(set(approve_steps).intersection(identities))
    if both:
        raise ValueError(
            'Approve each step once, with one form: ' + ', '.join(both) + (' is' if len(both) == 1 else ' are')
            + ' named by both --approve-step and --approval-identity. Use --approve-step STEP to approve what the '
            'run kept for review now, the form status lists in next_actions, or --approval-identity STEP=SHA256 '
            'to approve only while it still matches the identity you reviewed with build-manager review.')
    if (identities or approve_steps) and (not resume or not confirmed):
        raise ValueError('Step approval needs resume and confirmation after artifact/destination review.')
    if resume:
        retained, previous = load_run(Path(output) / 'result.json')
        if retained.identity != plan.identity:
            raise ValueError('Retained plan identity changed; preserve the original run.')
        recover_phase_records(plan, previous, cancelled=cancelled.is_set, preserve_unknown=True)
        pending = {row['id'] for row in previous['phases'] if row['status'] == 'awaiting_review'}
        external = {phase.id for phase in plan.phases if phase.effect in EXTERNAL}
        for step in (*identities, *approve_steps):
            if step not in pending or step not in external:
                raise ValueError('Approval must name a pending external step: ' + step)
            permission = approve(plan, step, previous, cancelled=cancelled.is_set)
            if step in identities and identities[step] != permission.identity:
                raise ValueError('Reviewed artifact identity changed; inspect the current preparation.')
            approvals.append(permission)
    report = Executor(cancelled=cancelled, event=event, event_format=event_format).run(
        plan, output, confirmed=confirmed, resume=resume, approvals=approvals, engine_review=engine_review,
        retry_failed=retry_failed, reconcile=reconcile, preset=None if resume else preset)
    if maintenance is not None:
        # Execution has released its leases. Project policy may now prune idle
        # caches; a maintenance error must not rewrite the workload's outcome.
        try:
            result = maintenance(plan)
        except (OSError, ValueError, RuntimeError) as error:
            from .redaction import Redactor
            result = dict(status='failed', error=Redactor()(str(error)))
        from .profiles import save_json
        try:
            with workspace_lock(output / 'supervisor.lock'):
                if (output / 'result.json').is_file():
                    save_json(output / 'storage-maintenance.json', result)
        except (OSError, RuntimeError):
            pass  # A resumed supervisor owns the report; never overwrite it.
        report = dict(report, storage_maintenance=result)
    return report


def read_logs(output, step, *, tail_lines=40, max_bytes=16384, recovery_log=None):
    """Read at most 64 KiB from a declared phase log; never follow arbitrary paths."""
    if type(tail_lines) is not int or not 1 <= tail_lines <= 1000:
        raise ValueError('Log tail must be 1–1000 lines.')
    if type(max_bytes) is not int or not 1 <= max_bytes <= 65536:
        raise ValueError('Log byte limit must be 1–65536.')
    output = Path(output).resolve()
    plan, report = load_run(output / 'result.json')
    phase = next((phase for phase in plan.phases if phase.id == step), None)
    if phase is None:
        raise ValueError('Unknown plan step: ' + step)
    row = next((row for row in report['phases'] if row['id'] == step), {})
    log = row.get('log')
    if log is None and row.get('status') == 'running':
        # Active intent rows predate the worker's completed log metadata.
        log = step + '.log'
    if recovery_log is not None or log != step + '.log':
        if not phase.infrastructure_recovery:
            raise ValueError('Step has no retained log yet: ' + step)
        from .infrastructure_recovery import recovery_log_reference
        log = recovery_log_reference(step, row, recovery_log)
    from .diagnostics import open_retained_log
    path = output / log
    try:
        with open_retained_log(output, log) as stream:
            size = stream.seek(0, 2)
            start = max(0, size - max_bytes)
            stream.seek(start)
            raw = stream.read(max_bytes)
    except ValueError as error:
        raise ValueError('Log must be a regular file inside its run directory.') from error
    lines = raw.decode('utf-8', errors='replace').splitlines()
    # Preserve even a partial last line so very long compiler errors stay useful.
    return dict(step=step, log=str(path), text='\n'.join(lines[-tail_lines:]),
                truncated=bool(start or len(lines) > tail_lines), bytes_read=len(raw))
