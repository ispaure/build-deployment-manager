# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Argument-based planning, execution and bounded evidence for automation."""
import argparse
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import os
import signal
import sys
from threading import Event, Lock
import traceback

from commonUtils.runtime.diagnostics import DebugLogger, LoggingOptions, Severity
from commonUtils.runtime.operations import OperationCancelled

from .api import (API_VERSION, ManagerAPI, plan_info, read_logs, read_status,
                  review_run, run_plan, summarize_run_report)
from .event_stream import EVENT_FORMATS
from .models import Plan
from .redaction import Redactor


class ArgumentError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ArgumentError(message)


def assignments(values):
    result = {}
    for value in values:
        key, separator, text = value.partition('=')
        if not separator or not key or key in result:
            raise ValueError('Expected distinct NAME=VALUE arguments.')
        result[key] = text
    return result


def redact(value):
    # One environment scan per record. Test-progress records contain thousands
    # of independent strings; constructing a filter for each one stalls output.
    filter_text = Redactor()
    def visit(item):
        if isinstance(item, str):
            filter_text.private_key = False
            try:
                return ''.join(filter_text(line) for line in item.splitlines(keepends=True))
            finally:
                filter_text.private_key = False
        if isinstance(item, dict):
            return {key: visit(value) for key, value in item.items()}
        if isinstance(item, (list, tuple)):
            return [visit(value) for value in item]
        return item
    return visit(value)


# The real standard output while a command runs under json_only_stdout; None otherwise.
RECORDS = None
# Commands that hand standard output to the command they run, or print a lease record there.
STDOUT_COMMANDS = {'slot', 'simulator'}


def emit(value):
    # build-manager slot leaves stdout to the command it runs; its own record goes to stderr.
    stream = sys.stderr if value.get('command') == 'slot' else RECORDS or sys.stdout
    print(json.dumps(redact(value), ensure_ascii=True), file=stream, flush=True)


@contextmanager
def json_only_stdout():
    """Keep standard output for the JSON records emit() writes, whatever else runs meanwhile.

    While a command runs, file descriptor 1 points at standard error, so a stray print, a
    child process that inherits it (Xcode refreshing a profile, a tool installer) or a C
    library writes there instead. emit() writes to the saved real standard output. When
    stdout isn't a file descriptor (a test capturing it), nothing changes.
    """
    global RECORDS
    try:
        sys.stdout.flush()
        if sys.stdout.fileno() != 1:
            raise ValueError
        saved = os.dup(1)
    except (AttributeError, OSError, ValueError):
        yield
        return
    try:
        os.dup2(2, 1)
    except OSError:
        os.close(saved)
        yield
        return
    RECORDS = os.fdopen(saved, 'w', encoding='utf-8', closefd=False)
    try:
        yield
    finally:
        try:
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
        RECORDS.flush()
        RECORDS = None
        os.dup2(saved, 1)
        os.close(saved)


class StderrSink:
    """Human-readable diagnostics on stderr; stdout stays one JSON record per line.

    Colour only on an interactive terminal, and never when NO_COLOR is set.
    """

    def __init__(self, stream=None):
        self.stream = stream

    def __call__(self, event):
        stream = self.stream or sys.stderr
        colour = stream.isatty() and not os.environ.get('NO_COLOR')
        stream.write((event.colored if colour else event.text).rstrip('\n') + '\n')
        stream.flush()


def cli_logger():
    # No presenter: a command-line run never opens a window.
    return DebugLogger(options=LoggingOptions(project_prefix='build-manager', use_time_delta=False),
                       sinks=(StderrSink(),), presenter=None, raise_critical=False)


def report_failure(severity, title, message, error=None):
    """Log a failure to stderr; tracebacks go with internal and request failures."""
    filter_text = Redactor()
    logger = cli_logger()
    logger.log_debug(severity, title, filter_text(message))
    if error is not None and (severity == Severity.CRITICAL or os.environ.get('BUILD_MANAGER_TRACEBACK')):
        logger.log_debug(Severity.DEBUG, 'traceback',
                         filter_text(''.join(traceback.format_exception(error)).rstrip()))


def report_submodule_update(plan):
    """Name each ticked submodule's update on stderr: moved, already current, or why it stayed."""
    from .submodule_sync import summary_lines
    adapter = getattr(plan, 'adapter', None)
    outcome = adapter.get('submodule_sync') if isinstance(adapter, dict) else None
    if not isinstance(outcome, dict) or not outcome.get('submodules'):
        return {}
    logger = cli_logger()
    for row, line in zip(outcome['submodules'] + [None], summary_lines(outcome)):
        logger.log_debug(Severity.WARNING if row and row['status'] == 'skipped' else Severity.INFO, 'plan', line)
    return dict(submodule_sync=outcome)


def warn_undefined_names(plan):
    """Name the plan's source warnings on stderr before work starts: undefined names, moved submodules."""
    from .review_presentation import moved_submodules_warning, undefined_names_warning
    try:
        if not hasattr(plan, 'source'):
            from .models import Plan
            plan = Plan.load(Path(plan))
        names = plan.source.get('undefined_names')
        moved = plan.adapter.get('moved_submodules')
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return
    if names:
        cli_logger().log_debug(Severity.WARNING, 'plan', undefined_names_warning(names))
    if moved:
        cli_logger().log_debug(Severity.WARNING, 'plan', moved_submodules_warning(moved))


@contextmanager
def cancellation():
    cancelled = Event()
    previous = {}
    try:
        for name in (signal.SIGINT, signal.SIGTERM):
            previous[name] = signal.signal(name, lambda *_: cancelled.set())
        yield cancelled
    finally:
        for name, handler in previous.items():
            signal.signal(name, handler)


def unknown_steps(output):
    """IDs of a saved run's steps whose outcome is unknown."""
    try:
        report = json.loads((Path(output) / 'result.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return [row['id'] for row in report.get('phases', []) if isinstance(row, dict) and row.get('status') == 'unknown']


def reconciler_for(args):
    """The reconciler a resume uses: always with --reconcile; with plain --confirm, when every
    unknown step is a Manager device install, which reconciling reads and, only if the build
    isn't there, installs again as the confirmed plan says."""
    from .models import Plan
    from .reconcilers import reconcilable, reconciler
    if args.reconcile:
        return reconciler(Plan.load(args.output / 'plan.json'))
    if not args.confirm:
        return None
    unknown = unknown_steps(args.output)
    if not unknown:
        return None
    plan = Plan.load(args.output / 'plan.json')
    return reconciler(plan) if set(reconcilable(plan, unknown)) == set(unknown) else None


def unknown_notice(output, summary):
    """What a resume left unsettled, and the command that settles it, or {}."""
    unknown = [row['id'] for row in summary.get('phases', []) if row.get('status') == 'unknown']
    if not unknown:
        return {}
    try:
        from .models import Plan
        from .reconcilers import reconcilable
        checked = reconcilable(Plan.load(Path(output) / 'plan.json'), unknown)
    except (OSError, ValueError):
        checked = []
    message = ('Not retried, because their outcome is unknown: ' + ', '.join(unknown) + '. ')
    if checked:
        message += ('Device installs (' + ', '.join(checked) + ') are checked on the device with '
                    'resume RUN --reconcile --confirm, which installs again only if the build is not there. ')
    if set(checked) != set(unknown):
        message += 'Check the others with their provider, then retire the run or start a new one.'
    return dict(needs_reconcile=unknown, reconcilable=checked, notice=message.strip())


def authorize_deliveries(plan):
    from .workflows import authorize_deliveries as authorize
    return authorize(plan)


def parser_for_cli():
    parser = Parser(description=__doc__)
    parser.add_argument('--registry', type=Path, help='Explicit private config directory (before command)')
    sub = parser.add_subparsers(dest='command', required=True)
    layout = sub.add_parser('init', help='Lay out a project the standard way, writing only missing files')
    layout.add_argument('path', type=Path)
    layout.add_argument('--name', required=True)
    layout.add_argument('--project-id', required=True)
    layout.add_argument('--kind', choices=('python', 'command'), default='python')
    layout.add_argument('--package', help='The Python package under src/; derived from --name by default')
    layout.add_argument('--command', nargs=argparse.REMAINDER, dest='argv',
                        help='For --kind command: the Check operation\'s command (last option)')
    init = sub.add_parser('init-project', help='Create a command descriptor without overwriting existing files')
    init.add_argument('path', type=Path)
    init.add_argument('--name', required=True)
    init.add_argument('--project-id', required=True)
    init.add_argument('--command', nargs=argparse.REMAINDER, required=True, dest='argv')
    check = sub.add_parser('check-project', help='Check registered adapter files/imports/settings without running workloads')
    check.add_argument('--project')
    preparing = check.add_mutually_exclusive_group()
    preparing.add_argument('--prepare', action='store_true', default=None,
                           help='Prepare every advertised combination without running it (the default for command '
                                'projects); adapter preparation may capture sources or prune owned outputs')
    preparing.add_argument('--no-prepare', action='store_false', dest='prepare',
                           help='Check settings only; the status is then not_checked')
    check.add_argument('--strict', action='store_true',
                       help='Exit 1 unless the status is passed: warnings and not_checked fail too')
    sub.add_parser('where', help='Show which Manager source and interpreter this build-manager command runs')
    queue = sub.add_parser('queue', help='Show the host load, each work class\'s slots and waiting line, and booted simulators')
    queue.add_argument('--no-devices', action='store_false', dest='devices', help='Leave out booted simulators')
    reap = sub.add_parser('reap', help='Shut down booted simulators nothing has used past their idle timeout')
    reap.add_argument('--dry-run', action='store_true', default=None,
                      help='List what would be shut down, and shut nothing down')
    slot = sub.add_parser('slot', help='Run a command in a host-wide work-class slot shared with every run and project')
    from .scheduler import CLASSES
    slot.add_argument('--class', dest='work_class', required=True, choices=CLASSES,
                      help='compile, metal-check, simulator, device or io')
    slot.add_argument('--wait', type=float, metavar='SECONDS',
                      help='Most seconds to queue for a slot (default: until one frees); exit 75 if none did')
    slot.add_argument('--priority', choices=('low', 'normal', 'high'),
                      help='Its place in the host-wide line (default: the running step\'s, else normal)')
    slot.add_argument('--project', default='', help='Whose fair share it counts against (default: the running step\'s)')
    slot.add_argument('--hold', action='store_true',
                      help='Without a command: print one JSON line once held, keep the slot until stdin closes')
    slot.add_argument('slot_command', nargs=argparse.REMAINDER, metavar='-- COMMAND',
                      help='The command to run while the slot is held')
    tooling = sub.add_parser('tooling', help='Check project tooling before adapter imports; explicitly repair its declared dependencies')
    tooling.add_argument('--project')
    tooling.add_argument('--install-cli', action='store_true',
                         help='Write a build-manager wrapper that runs this Manager; needs --confirm')
    tooling.add_argument('--bin', type=Path, help='Folder for --install-cli; default ~/.local/bin')
    tooling.add_argument('--shared', action='store_true',
                         help="Check the Manager's shared host tools (pinned Node and Rust, Android SDK, JDK, "
                              "and whether inherited build tools such as ccache start) instead of a project's")
    tooling.add_argument('--update', action='store_true', help='Run the project-owned installer for its declared dependency pin')
    tooling.add_argument('--confirm', action='store_true', help='Confirm updating only the project-owned environments')
    sub.add_parser('list', help='List project registrations')
    add = sub.add_parser('add', help='Register a trusted project checkout')
    add.add_argument('path', type=Path)
    add.add_argument('--name', help='Unique local name for this checkout and its settings folder')
    for name in ('select', 'remove', 'trust', 'inspect'):
        named = sub.add_parser(name, help={'select': 'Make this registration the default for commands without --project',
                                          'remove': 'Remove this registration without touching the checkout',
                                          'trust': 'Explicitly record the reviewed current project descriptor',
                                          'inspect': 'Inspect the current registration and descriptor without executing project code'}[name])
        named.add_argument('project', nargs='?', help='The registration, as a name or project ID; or use --project')
        named.add_argument('--project', dest='project_option', metavar='PROJECT', help='The same as the PROJECT argument')
    locate = sub.add_parser('locate', help='Point a registration at its moved checkout')
    locate.add_argument('project')
    locate.add_argument('path', type=Path)
    layout = sub.add_parser('set-results-layout', help='Choose where this registration writes fresh Manager runs')
    layout.add_argument('project')
    layout.add_argument('layout', choices=('tmp', 'descriptor'),
                        help='Use tmp/build-manager/runs or the descriptor results directory')
    for name in ('capabilities', 'inputs', 'history', 'presets'):
        command = sub.add_parser(name, help={
            'capabilities': 'Discover declared operations, suites, inputs and host backends',
            'inputs': 'Query trusted adapter input defaults and dynamic choices',
            'history': 'List recent project-owned runs', 'presets': 'List saved project presets'}[name])
        command.add_argument('--project')
        if name == 'history':
            command.add_argument('--limit', type=int, default=20)
    simulator = sub.add_parser('simulator', help='List, create, adopt or delete project iOS simulators through the ownership ledger')
    simulator_actions = simulator.add_subparsers(dest='simulator_action', required=True)
    simulator_actions.add_parser('list', help='Ledger records and every simulator\'s owner (recorded, xcode-default, unowned)')
    create_simulator = simulator_actions.add_parser('create', help='Create a simulator recorded for a project')
    create_simulator.add_argument('name')
    create_simulator.add_argument('--device-type', required=True, help='simctl device type, such as com.apple.CoreSimulator.SimDeviceType.iPhone-17')
    create_simulator.add_argument('--runtime', required=True, help='simctl runtime, such as com.apple.CoreSimulator.SimRuntime.iOS-27-3')
    create_simulator.add_argument('--project', required=True, help='Owning project ID, name or checkout path')
    create_simulator.add_argument('--purpose', help='Why it exists, shown in the ledger')
    adopt_simulator = simulator_actions.add_parser('adopt', help='Record an existing unowned simulator as a project\'s')
    adopt_simulator.add_argument('udid')
    adopt_simulator.add_argument('--project', required=True, help='Owning project ID, name or checkout path')
    adopt_simulator.add_argument('--purpose', default='adopted', help='Why it exists, shown in the ledger')
    lease_simulator = simulator_actions.add_parser(
        'lease', help='Run a command on a shared simulator the Manager lends, then reset it')
    lease_simulator.add_argument('--project', help='Project ID, name or checkout path the lease is for '
                                 '(default: BUILD_MANAGER_PROJECT_ID)')
    lease_simulator.add_argument('--device-type', help='simctl device type (default: the newest plain model of --family)')
    lease_simulator.add_argument('--runtime', help='simctl runtime (default: the newest available iOS runtime)')
    lease_simulator.add_argument('--family', choices=('iphone', 'ipad', 'duo'), default='iphone')
    lease_simulator.add_argument('--fresh', action='store_true',
                                 help='Erase the simulator before the command runs and after it ends')
    lease_simulator.add_argument('--hold', action='store_true',
                                 help='Without a command: print the lease as one JSON line, hold it until stdin closes')
    lease_simulator.add_argument('--purpose', help='Why the lease is held, shown in simulator list')
    lease_simulator.add_argument('--timeout', type=float, help='Seconds to wait for a free shared simulator (default 1800)')
    lease_simulator.add_argument('lease_command', nargs=argparse.REMAINDER, metavar='-- COMMAND',
                                 help='The command; {udid} in an argument becomes the device UDID')
    delete_simulator = simulator_actions.add_parser('delete', help='Shut down and delete a recorded simulator and its data')
    delete_simulator.add_argument('udid')
    delete_simulator.add_argument('--name', required=True, help='The device name, which must match its record')
    delete_simulator.add_argument('--confirm', action='store_true', help='Authorize erasing the simulator; this cannot be undone')
    version = sub.add_parser('set-version', help='Explicitly edit the trusted project’s tracked app version')
    version.add_argument('value')
    version.add_argument('--project')
    plan = sub.add_parser('plan', help='Prepare a project-owned operation without executing it')
    plan.add_argument('--project')
    plan.add_argument('--preset', help='Use a saved project preset')
    plan.add_argument('--authorize-deliveries', action='store_true',
                      help='Prepare selected Firebase, Google Play, TestFlight and GitHub deliveries for confirmation at run start')
    plan.add_argument('--operation')
    plan.add_argument('--target')
    plan.add_argument('--backend')
    plan.add_argument('--pattern', default='', help='Focused test pattern within the suite; blank runs the full suite')
    plan.add_argument('--suite', help='Project-declared test suite ID')
    journey = sub.add_parser('journey', help='Prepare multi-platform validation/delivery')
    journey.add_argument('--project')
    journey.add_argument('--goal', choices=('validate', 'deliver'), default='validate')
    journey.add_argument('--platform', action='append', default=[], dest='platforms')
    journey.add_argument('--destination', action='append', default=[], dest='destinations')
    journey.add_argument('--execution', action='append', default=[], help='Platform=backend')
    for command in (plan, journey):
        command.add_argument('--revision', default='working-tree')
        command.add_argument('--release-tag', default='', help='Custom release identifier; blank keeps the project naming policy')
        command.add_argument('--run-value', action='append', default=[], help='Declared field=value for this run only')
        command.add_argument('--output', type=Path, required=True, help='Prepared plan JSON file')
    sub.choices['plan'].add_argument('--exclude-destination', action='append', default=[],
                                    help='Omit a saved preset delivery destination for this run only; '
                                         'excluding every destination prepares validation only')
    sub.add_parser('show-plan', help='Read a trusted plan without executing it').add_argument('plan', type=Path)
    storage = sub.add_parser('storage', help='List or explicitly remove adapter-owned generated outputs')
    storage.add_argument('--project')
    storage.add_argument('--delete', action='append', default=[], metavar='GROUP=NAME',
                         help='Exact group and direct output name from storage inventory; repeat for each output')
    storage.add_argument('--confirm', action='store_true', help='Confirm reviewed generated-output deletion')
    storage.add_argument('--retire-workflow', metavar='NAME_OR_PATH', help='Retire a saved workflow by unique name or exact history path; retain its evidence')
    storage.add_argument('--interrupted', action='store_true',
                         help='With --retire-workflow: settle a run still recorded as running whose controller is gone')
    storage.add_argument('--retention', action='store_true',
                         help='Preview what command-storage retention would remove now and why; with --apply --confirm, apply it')
    storage.add_argument('--apply', action='store_true', help='With --retention: remove what the preview lists')
    storage.add_argument('--latest', action='store_true',
                         help="With --retention: keep only each operation's newest completed run, whatever the "
                              "project's count and age limits")
    general = sub.add_parser('settings', help='View or set general (host-wide) settings that projects inherit')
    general_sections = general.add_subparsers(dest='section', required=True)
    apple = general_sections.add_parser('apple', help='The general Apple signing team and profile style')
    team = apple.add_mutually_exclusive_group()
    team.add_argument('--team', help='The 10-character Apple team ID projects without their own inherit')
    team.add_argument('--clear-team', action='store_true', help='Stop providing a general team')
    apple.add_argument('--style', choices=['automatic'], help='The general profile style')
    apple.add_argument('--project', help="With --team, set this project's own team; with --reset-team or "
                       '--reset-profile, make it inherit the general setting again')
    apple.add_argument('--reset-team', action='store_true', help="With --project: drop the project's own team")
    apple.add_argument('--reset-profile', action='store_true',
                       help="With --project: drop the project's own profile choice (back to Automatic or the general style)")
    submodules = general_sections.add_parser(
        'submodules', help="A project's submodules and whether each is updated to the latest of the branch it "
                           'follows before each plan; set with the options below, read back without them')
    submodules.add_argument('--project')
    submodules.add_argument('--update', action='append', default=[], metavar='PATH',
                            help='Update this submodule before each plan (fetch, move to the branch tip, commit '
                                 'only its pin here; never pushed); repeat for more')
    submodules.add_argument('--no-update', action='append', default=[], metavar='PATH',
                            help='Stop updating this submodule; it builds at its committed pin again')
    submodules.add_argument('--branch', action='append', default=[], metavar='PATH=BRANCH',
                            help='The branch this submodule follows instead of its default')
    submodules.add_argument('--reset-branch', action='append', default=[], metavar='PATH',
                            help='Follow the default branch again: .gitmodules, else the remote default, else main')
    retire = general_sections.add_parser('retire-keys', help="List the keys in a project's private settings that "
                                         'nothing declares any more; with --apply, remove them, keeping a receipt')
    retire.add_argument('--project')
    retire.add_argument('--key', action='append', default=[], help='Retire only this stale key; repeat for more')
    retire.add_argument('--apply', action='store_true', help='Remove the listed (or named) stale keys')
    retry = sub.add_parser('retry-device', help='Prepare a separate retry of a failed device connection or uncertain install')
    retry.add_argument('run', type=Path)
    retry.add_argument('--step', required=True)
    retry.add_argument('--connection', metavar='IP:PORT', help='New wireless debugging endpoint for the same supported Android recipient')
    retry.add_argument('--output', type=Path, required=True, help='New plan file; does not execute the install')
    launch = sub.add_parser('launch', help='List or open the builds a saved run retained: on this Mac, in an iOS Simulator or Android emulator, or on Linux/Windows when this is that OS')
    launch.add_argument('run', type=Path, help='Run folder or its result.json')
    which = launch.add_mutually_exclusive_group()
    which.add_argument('--list', action='store_true', help='Only list the run\'s launchable builds')
    which.add_argument('--index', type=int, help='Open the build with this index from --list')
    latest = sub.add_parser('install-latest', help='Install the newest kept build of apps already on a listed device, '
                                'without building; each is a saved run in its project')
    latest.add_argument('--device', required=True, action='append',
                        help='Device ID from Manager settings › Devices; repeat for more, installed one device at a time')
    latest.add_argument('--exclude', action='append', default=[], metavar='PROJECT',
                        help="Leave out this project's apps (name or registration ID); repeat for more")
    latest.add_argument('--no-open', action='store_true',
                        help='Never open an app after installing it, whatever the device catalog says')
    latest.add_argument('--wait-minutes', type=int, default=0, metavar='MINUTES',
                        help='Wait up to this long for each device to be reachable and unlocked before installing '
                             'on it (0-1440); without it, a device that is away fails at once')
    choice = latest.add_mutually_exclusive_group(required=True)
    choice.add_argument('--app', action='append', default=None, help='Bundle or package ID; repeat for more')
    choice.add_argument('--all', action='store_true',
                        help='Every app already on the device that has a newer kept build; add --include-new for '
                             'apps not on it yet')
    latest.add_argument('--include-new', action='store_true',
                        help="With --all, also apps not on the device yet whose project's saved presets list it, "
                             'from the newest passed run that kept a package for it')
    latest.add_argument('--confirm', action='store_true', help='Authorize the installs; without it, only list them')
    latest.add_argument('--device-wait', type=int, default=0, metavar='SECONDS',
                        help='How long an install waits for someone to unlock or wake the device (0-3600)')
    send = sub.add_parser('send-build', help='Install the build a saved run made on a listed device, whether or not it '
                          'has the app yet; nothing is built')
    send.add_argument('run_directory', type=Path)
    send.add_argument('--project')
    send.add_argument('--device', required=True, help='Device ID from Manager settings › Devices')
    send.add_argument('--sha256', help='Which package, when the run made several for this device')
    send.add_argument('--confirm', action='store_true', help='Authorize the install; without it, only list the builds')
    send.add_argument('--device-wait', type=int, default=0, metavar='SECONDS',
                      help='How long the install waits for someone to unlock or wake the device (0-3600)')
    fleet = sub.add_parser('fleet', help='Deliver every registered project whose source moved on since its last '
                           'delivery, each with its own saved preset, all at once')
    fleet.add_argument('--project', action='append', default=[], metavar='PROJECT',
                       help='Deliver this project (name or registration ID) whatever its last delivery; repeat for more. '
                            'Default: every project whose HEAD moved on since its last delivery')
    fleet.add_argument('--exclude', action='append', default=[], metavar='PROJECT',
                       help='Leave this project out (name or registration ID); repeat for more')
    fleet.add_argument('--preset', action='append', default=[], metavar='PROJECT=PRESET',
                       help="Use this saved preset for a project; default: its last delivery's, or its only delivery preset")
    fleet.add_argument('--dry-run', action='store_true', help='Only list what would run: project, preset, revision, '
                       'devices and destinations')
    fleet.add_argument('--jobs', type=int, default=0, metavar='N',
                       help='Start at most N projects at once (default 0: all; the host queue bounds the work)')
    fleet.add_argument('--confirm', action='store_true', help="Confirm each run's authorized external effects, as start --confirm")
    fleet.add_argument('--authorize-deliveries', action='store_true',
                       help='With --confirm, authorize selected deliveries at start, as start --authorize-deliveries')
    fleet.add_argument('--device-wait', type=int, default=0, metavar='SECONDS',
                       help='How long each install waits for someone to unlock or wake a device (0-3600)')
    pending = sub.add_parser('install-pending', help='Install the builds that runs could not install because the device '
                             'was locked, asleep or away; never opens the app')
    pending.add_argument('--device', help='Only this device ID (the --device of the install step); default every device')
    pending.add_argument('--project', help='Only this registration')
    pending.add_argument('--hours', type=int, default=72, help='Only runs started in the last this many hours (1-720)')
    pending.add_argument('--confirm', action='store_true', help='Authorize the installs; without it, only list them')
    pending.add_argument('--device-wait', type=int, default=0, metavar='SECONDS',
                         help='How long each install waits for someone to unlock or wake the device (0-3600)')
    pending.add_argument('--watch', action='store_true', help='With --confirm, stay and install each build as its '
                         'device comes back reachable and unlocked')
    pending.add_argument('--watch-minutes', type=int, default=60, help='How long --watch stays (1-1440)')
    listed = sub.add_parser('transfers', help='List device transfers running now and recently finished, from any process')
    listed.add_argument('--cancel', metavar='REQUEST', help='Stop one started by install-latest, send-build or a window, '
                        'by the request ID this list gives')
    retained = sub.add_parser('retained-delivery', help='Prepare a new project-owned delivery from a saved run; does not execute it')
    retained.add_argument('run_directory', type=Path)
    retained.add_argument('--project')
    retained.add_argument('--destination', action='append', required=True, dest='destinations')
    retained.add_argument('--run-value', action='append', default=[], help='Declared field=value for the new recipients/delivery')
    retained.add_argument('--output', type=Path, required=True, help='Fresh prepared plan JSON file')
    save = sub.add_parser('save-preset', help='Save project choices in the existing GUI/CLI registry')
    save.add_argument('name')
    save.add_argument('--project')
    save.add_argument('--file', type=Path, required=True, help='JSON object in the existing saved-selection schema')
    save.add_argument('--replace', action='store_true')
    start = sub.add_parser('start', help='Prepare and run a saved project preset; delivery pauses for review by default')
    start.add_argument('--authorize-deliveries', action='store_true',
                       help='With --confirm, authorize selected Firebase, Google Play, TestFlight and GitHub deliveries at start')
    start.add_argument('--project')
    start.add_argument('--preset', required=True)
    start.add_argument('--run-value', action='append', default=[], help='Declared field=value for this run only')
    start.add_argument('--exclude-destination', action='append', default=[], help='Omit one delivery destination for this run; keeps all platform validation. '
                       'Excluding every destination runs the preset as validation only')
    start.add_argument('--output', type=Path, help='Fresh run directory; defaults to project results')
    run = sub.add_parser('run', help='Execute a reviewed trusted plan and return a compact outcome')
    run.add_argument('plan', type=Path)
    run.add_argument('--output', type=Path,
                     help='Fresh run directory; defaults to a new folder in the project results, where '
                          'History and storage cleanup find it')
    run.add_argument('--project', help='Registration whose results receive the run when --output is omitted')
    resume = sub.add_parser('resume', help='Continue the retained plan in an existing run directory')
    resume.add_argument('output', type=Path)
    for command in (run, resume, start):
        command.add_argument('--expect-identity', help='Require the reviewed plan SHA256')
        command.add_argument('--confirm', action='store_true', help='Confirm authorized external effects')
        command.add_argument('--events', action='store_true', help='Stream JSONL events before the final result')
        command.add_argument('--event-format', choices=EVENT_FORMATS, default='snapshot',
                             help='With --events, choose snapshot events or versioned compact test inventories')
        command.add_argument('--device-wait', type=int, default=0, metavar='SECONDS',
                             help='How long an iPhone or iPad install waits for someone to unlock or wake a '
                                  'device that refused it (0-3600; default 0: return at once with a resumable '
                                  'step and the device in device_actions)')
    resume.add_argument('--no-retry-failed', action='store_true', help='Keep failed checks and blocked steps; continue independently ready work only')
    resume.add_argument('--approval-identity', action='append', default=[], help='Reviewed pending STEP=SHA256 from review')
    resume.add_argument('--approve-step', action='append', default=[], metavar='STEP',
                        help='Authorize this named pending action using its verified retained artifacts; requires --confirm. Use --no-retry-failed to preserve other failed branches')
    resume.add_argument('--engine-review-identity', help='Explicitly reviewed old/new engine identity from review; preserves provenance')
    resume.add_argument('--reconcile', action='store_true',
                        help="Check unknown device installs on the device first: passed with proof, else installed again. "
                             "Plain --confirm does this too when every unknown step is a device install")
    cancel = sub.add_parser('cancel', help='Request cooperative cancellation of an admitted live run; does not wait for cleanup')
    cancel.add_argument('output', type=Path)
    cancel.add_argument('--expect-identity', help="Reviewed plan SHA256 (result.json plan_identity); default: the plan of the run directory given")
    cancel.add_argument('--expect-attempt', help='Optional previously inspected live attempt nonce')
    cancel.add_argument('--confirm', action='store_true', help='Authorize stopping this run; completed effects are not undone')
    for name in ('status', 'logs', 'review'):
        command = sub.add_parser(name, help={
            'status': 'Read a compact retained outcome', 'logs': 'Read a bounded step log tail',
            'review': 'Verify prepared artifacts and obtain delivery review identities'}[name])
        if name == 'status':
            command.add_argument('output', type=Path, nargs='?', help='Run directory; or use --project')
            command.add_argument('--project', help="Show this project's latest run instead of a run directory")
            command.add_argument('--full', action='store_true', help='Return complete result.json evidence')
        else:
            command.add_argument('output', type=Path, help='Run directory')
        if name == 'logs':
            from .infrastructure_recovery import RECOVERY_LOGS
            command.add_argument('--step', required=True)
            command.add_argument('--recovery-log', choices=RECOVERY_LOGS,
                                 help='Read the selected retained test attempt or recovery check')
            command.add_argument('--tail-lines', type=int, default=40)
            command.add_argument('--max-bytes', type=int, default=16384)
    return parser


def execute(args, api):
    registry = api.registry
    command = args.command
    if command in ('select', 'remove', 'trust', 'inspect'):
        given = {value for value in (args.project, args.project_option) if value}
        if len(given) != 1:
            raise ArgumentError(f'{command} needs one project, as an argument or with --project.'
                                if not given else 'Give the project once, as an argument or with --project.')
        args.project = given.pop()
    if command == 'where':
        from .cli_install import where
        return where()
    if command == 'slot':
        from .scheduler import slot
        return slot(args.work_class, args.slot_command, wait=args.wait, hold=args.hold, project=args.project,
                    priority=args.priority)
    if command == 'queue':
        from .scheduler import overview
        return dict(overview(devices=args.devices), status='passed')
    if command == 'reap':
        from .idle_reaper import run as reap_now
        return reap_now(dry_run=args.dry_run)
    if command == 'tooling' and args.install_cli:
        if args.project or args.shared or args.update:
            raise ArgumentError('Use --install-cli on its own, with --confirm and an optional --bin.')
        from .cli_install import install
        return install(args.bin, confirmed=args.confirm)
    if command == 'tooling' and args.bin is not None:
        raise ArgumentError('Use --bin only with --install-cli.')
    if command == 'tooling' and args.shared:
        if args.project:
            raise ArgumentError('Use --shared or --project, not both.')
        if args.confirm and not args.update:
            raise ArgumentError('Use --confirm only with an explicit tooling --update.')
        from . import host_tools
        return host_tools.repair(confirmed=args.confirm) if args.update else host_tools.status()
    if command == 'tooling':
        if args.confirm and not args.update:
            raise ArgumentError('Use --confirm only with an explicit tooling --update.')
        if args.update and not args.confirm:
            raise ArgumentError('Project tooling --update requires --confirm.')
        return api.update_tooling(args.project, confirmed=args.confirm) if args.update else api.tooling_status(args.project)
    if command == 'init':
        from .project_init import init as initialize
        return initialize(args.path, args.name, args.project_id, args.kind, args.package, args.argv)
    if command == 'init-project':
        from .onboarding import scaffold
        return scaffold(args.path, args.name, args.project_id, args.argv)
    if command == 'check-project':
        from .onboarding import probe_adapter
        return probe_adapter(registry, args.project, prepare_plan_matrix=args.prepare)
    if command == 'list':
        return registry.read()
    if command == 'add':
        return dict(registration=registry.add(args.path, name=args.name))
    if command == 'locate':
        registry.locate(registry.project_key(args.project), args.path)
        return dict(status='located')
    if command == 'set-results-layout':
        return registry.set_results_layout(registry.project_key(args.project), args.layout)
    if command == 'inspect':
        row, descriptor = registry.resolve(registry.project_key(args.project))
        return dict(registration=row, descriptor=descriptor)
    if command in ('select', 'remove', 'trust'):
        # Like --project elsewhere: a registration key, project ID, name or checkout path.
        getattr(registry, command)(registry.project_key(args.project))
        return dict(status=command)
    if command == 'simulator':
        action = args.simulator_action
        if action == 'list':
            return api.simulators()
        if action == 'create':
            return api.create_simulator(args.name, args.device_type, args.runtime, project=args.project, purpose=args.purpose)
        if action == 'adopt':
            return api.adopt_simulator(args.udid, project=args.project, purpose=args.purpose)
        if action == 'lease':
            return api.lease_simulator(args.lease_command, project=args.project, device_type=args.device_type,
                                       runtime=args.runtime, family=args.family, fresh=args.fresh,
                                       purpose=args.purpose, timeout=args.timeout, hold=args.hold)
        return api.delete_simulator(args.udid, name=args.name, confirmed=args.confirm)
    if command == 'set-version':
        return api.set_app_version(args.value, args.project)
    if command in ('capabilities', 'inputs', 'presets'):
        return getattr(api, command)(args.project)
    if command == 'storage':
        if args.apply and not args.retention:
            raise ArgumentError('--apply goes with --retention.')
        if args.latest and not args.retention:
            raise ArgumentError('--latest goes with --retention.')
        if args.interrupted and not args.retire_workflow:
            raise ArgumentError('--interrupted goes with --retire-workflow.')
        if args.retention:
            if args.delete or args.retire_workflow:
                raise ArgumentError('Preview retention separately from deleting outputs or retiring workflows.')
            return api.storage_retention(args.project, apply=args.apply, confirmed=args.confirm, latest=args.latest)
        if args.retire_workflow:
            if args.delete:
                raise ArgumentError('Retire workflows separately from deleting outputs.')
            return api.retire_run(args.retire_workflow, project=args.project, confirmed=args.confirm,
                                  interrupted=args.interrupted)
        if not args.delete:
            if args.confirm:
                raise ArgumentError('Choose exact storage outputs with --delete before confirming.')
            return dict(entries=api.storage_inventory(args.project))
        selections = {}
        for value in args.delete:
            group, separator, name = value.partition('=')
            if not separator or not group or not name:
                raise ArgumentError('Storage deletion requires GROUP=NAME from the inventory.')
            selections.setdefault(group, []).append(name)
        return api.delete_storage(selections, project=args.project, confirmed=args.confirm)
    if command == 'settings' and args.section == 'submodules':
        return api.submodule_settings(args.project, update=args.update, no_update=args.no_update,
                                      branches=assignments(args.branch), reset_branches=args.reset_branch)
    if command == 'settings' and args.section == 'retire-keys':
        return api.retire_settings(args.project, args.key, apply=args.apply)
    if command == 'settings':
        if args.clear_team and args.project:
            raise ArgumentError('Use --reset-team to make a project inherit the general team.')
        team = '' if args.clear_team else args.team
        resets = [name for name, on in (('team', args.reset_team), ('profile', args.reset_profile)) if on]
        return api.apple_signing_settings(team=team, style=args.style, project=args.project, resets=resets)
    if command == 'history':
        return api.history(args.project, args.limit)
    if command == 'save-preset':
        if args.file.stat().st_size > 262144:
            raise ValueError('Preset input is too large.')
        return api.save_preset(args.name, json.loads(args.file.read_text()),
                               project=args.project, replace=args.replace)
    if command == 'plan' and args.preset:
        if any((args.operation, args.target, args.backend, args.suite, args.pattern,
                args.release_tag, args.revision != 'working-tree')):
            raise ValueError('Preset planning uses its saved choices; do not combine explicit operation arguments.')
        prepared = api.prepare_preset(args.preset, project=args.project,
                run_overrides=assignments(args.run_value) if args.run_value else None,
                exclude_destinations=args.exclude_destination)
        if args.authorize_deliveries:
            prepared = authorize_deliveries(prepared)
        prepared.save(args.output)
        return dict(plan=str(args.output.resolve()), identity=prepared.identity, **report_submodule_update(prepared))
    if command == 'plan' and args.exclude_destination:
        raise ArgumentError('Destination exclusions require --preset.')
    if command in ('plan', 'journey'):
        options = dict(revision=args.revision, release_tag=args.release_tag)
        if args.run_value:
            options['run_overrides'] = assignments(args.run_value)
        if command == 'plan':
            if not all((args.operation, args.target, args.backend)):
                raise ArgumentError('Plan needs --preset or --operation, --target and --backend.')
            if args.suite:
                options['suite'] = args.suite
            prepared = api.prepare_plan(args.operation, args.target, args.backend, project=args.project,
                                        pattern=args.pattern, **options)
            warn_undefined_names(prepared)
            if args.authorize_deliveries:
                prepared = authorize_deliveries(prepared)
        elif command == 'run' and args.output is None:
            args.output = default_run_output(api, args.plan, args.project)
        else:
            if args.execution:
                choices = assignments(args.execution)
                if set(choices) - set(args.platforms):
                    raise ValueError('Execution choices must name selected platforms.')
                from .bridge import ProjectBridge
                capability = ProjectBridge(registry, args.project).journey_capability
                options['backends'] = {target: choices.get(target, capability['platforms'][target]['backend'])
                                       for target in args.platforms}
            prepared = api.prepare_journey(args.goal, args.platforms, args.destinations, project=args.project, **options)
        prepared.save(args.output)
        return dict(plan=str(args.output.resolve()), identity=prepared.identity, **report_submodule_update(prepared))
    if command == 'show-plan':
        return plan_info(Plan.load(args.plan))
    if command == 'retry-device':
        from .device_retry import prepare
        if args.output.exists():
            raise ValueError('Choose a new retry plan path; preserve existing evidence.')
        prepared = prepare(args.run, args.step, connection=args.connection)
        prepared.save(args.output)
        return dict(plan=str(args.output.resolve()), identity=prepared.identity, warning=prepared.settings['warning'])
    if command == 'launch':
        from .app_launch import describe, launch, run_launchables
        items = run_launchables(args.run)
        rows = [describe(item, index) for index, item in enumerate(items)]
        available = [index for index, item in enumerate(items) if item.available]
        index = args.index if args.index is not None else available[0] if len(available) == 1 and not args.list else None
        if index is None:
            return dict(builds=rows, launched=None)
        if not 0 <= index < len(items):
            raise ValueError('Choose a build index from --list.')
        return dict(builds=rows, launched=index, message=launch(items[index], progress=lambda text: print(text, file=sys.stderr, flush=True)))
    if command in ('install-latest', 'send-build'):
        from .device_notice import MAX_WAIT, WAIT_ENVIRONMENT
        from .latest_install import device_packages, install, rows_for, send_run, signing_issue
        if not 0 <= args.device_wait <= MAX_WAIT:
            raise ArgumentError('--device-wait takes 0 to ' + str(MAX_WAIT) + ' seconds.')
        if command == 'send-build':
            key, result = registry.project_key(args.project), args.run_directory / 'result.json'
            if not args.confirm:
                return dict(run=str(args.run_directory), device=args.device, installed=None, builds=[
                    dict(name=row['name'], sha256=row['sha256'], platform=row['platform'], app=row['app'],
                         issue=signing_issue(row, args.device)) for row in device_packages(result)])
            os.environ[WAIT_ENVIRONMENT] = str(args.device_wait)
            with cancellation() as cancelled:
                return send_run(registry, key, result, args.device, args.sha256, cancelled=cancelled)
        if not 0 <= args.wait_minutes <= 1440:
            raise ArgumentError('--wait-minutes takes 0 to 1440.')
        if args.include_new and not args.all:
            raise ArgumentError('--include-new goes with --all.')
        devices = list(dict.fromkeys(args.device))
        opens = False if args.no_open else None
        if not args.confirm:
            listed = []
            for device in devices:
                missing = []
                entry, rows = rows_for(registry, device, args.app, args.exclude, missing=missing,
                                       new=args.include_new)
                listed.append(dict(device=device, label=entry['label'], installed=None,
                                   opens_after_install=bool(entry['opens']) and not args.no_open, apps=[
                    dict(app=row['app'], project=row['project'], status=row['build_status'],
                         built_at=row['latest_build'].get('built_at', ''),
                         **({'kept_run': row['kept_run']} if row.get('kept_run') else {})) for row in rows],
                    **({'missing': missing} if missing else {})))
            return listed[0] if len(listed) == 1 else dict(installed=None, devices=listed)
        os.environ[WAIT_ENVIRONMENT] = str(args.device_wait)
        with cancellation() as cancelled:
            if len(devices) == 1 and not args.wait_minutes:
                return install(registry, devices[0], args.app, cancelled=cancelled, exclude=args.exclude, opens=opens,
                               new=args.include_new)
            from .latest_install import install_devices
            outcome = install_devices(registry, devices, args.app, exclude=args.exclude, opens=opens,
                                      wait_minutes=args.wait_minutes, cancelled=cancelled, new=args.include_new)
            return dict(outcome['devices'][0], status=outcome['status']) if len(devices) == 1 else outcome
    if command == 'fleet':
        from .device_notice import MAX_WAIT
        from . import fleet
        if not 0 <= args.device_wait <= MAX_WAIT:
            raise ArgumentError('--device-wait takes 0 to ' + str(MAX_WAIT) + ' seconds.')
        if args.jobs < 0:
            raise ArgumentError('--jobs takes 0 (all at once) or more.')
        if args.authorize_deliveries and not args.confirm:
            raise ArgumentError('Authorizing deliveries needs --confirm.')
        try:
            presets = assignments(args.preset)
        except ValueError as error:
            raise ArgumentError('--preset takes PROJECT=PRESET, once per project.') from error
        rows = fleet.plan_fleet(api, projects=args.project, exclude=args.exclude, presets=presets)
        if args.dry_run:
            return dict(dry_run=True, projects=rows)
        with cancellation() as cancelled:
            results = fleet.run_fleet(rows, cancelled=cancelled, jobs=args.jobs, argv_for=lambda row: fleet.start_argv(
                row, registry=args.registry, confirm=args.confirm, authorize_deliveries=args.authorize_deliveries,
                device_wait=args.device_wait))
        return dict(status=fleet.fleet_status(results), display_status=fleet.fleet_display(results),
                    projects=rows, results=results)
    if command == 'install-pending':
        from .device_notice import MAX_WAIT, WAIT_ENVIRONMENT
        from . import pending_installs
        if not 0 <= args.device_wait <= MAX_WAIT:
            raise ArgumentError('--device-wait takes 0 to ' + str(MAX_WAIT) + ' seconds.')
        if not 1 <= args.hours <= 720 or not 1 <= args.watch_minutes <= 1440:
            raise ArgumentError('--hours takes 1 to 720 and --watch-minutes 1 to 1440.')
        if args.watch and not args.confirm:
            raise ArgumentError('--watch installs, so it needs --confirm.')
        project = registry.project_key(args.project) if args.project else None
        if not args.confirm:
            found = pending_installs.find(registry, device=args.device, project=project, hours=args.hours)
            return dict(installed=None, pending=[{key: entry.get(key) for key in (
                'project', 'run', 'started_at', 'step', 'device', 'label', 'reason', 'action')} for entry in found])
        os.environ[WAIT_ENVIRONMENT] = str(args.device_wait)
        with cancellation() as cancelled:
            return pending_installs.finish(registry, device=args.device, project=project, hours=args.hours,
                                           watch=args.watch, watch_minutes=args.watch_minutes, cancelled=cancelled)
    if command == 'transfers':
        from .activity import request_cancel, transfers
        if args.cancel:
            request_cancel(args.cancel)
            return dict(request=args.cancel, cancellation='requested')
        return dict(transfers=transfers())
    if command == 'retained-delivery':
        if args.output.exists():
            raise ValueError('Choose a new plan path; preserve existing evidence.')
        prepared = api.prepare_retained_delivery(args.run_directory, args.destinations, project=args.project,
            run_overrides=assignments(args.run_value) if args.run_value else None)
        prepared.save(args.output)
        return dict(plan=str(args.output.resolve()), identity=prepared.identity)
    if command == 'cancel':
        return api.cancel_run(args.output, expected_identity=args.expect_identity,
            expected_attempt=args.expect_attempt, confirmed=args.confirm)
    if command == 'status':
        if (args.output is None) == (args.project is None):
            raise ArgumentError('Status needs a run directory or --project, not both.')
        if args.project is not None:
            runs = api.history(args.project, limit=1)['runs']
            if not runs:
                raise ValueError('This project has no saved runs.')
            args.output = Path(runs[0]['path']).parent
        return read_status(args.output, full=args.full)
    if command == 'logs':
        return read_logs(args.output, args.step, tail_lines=args.tail_lines,
                         max_bytes=args.max_bytes, recovery_log=args.recovery_log)
    if command == 'review':
        with cancellation() as cancelled:
            return review_run(args.output, cancelled=cancelled)
    if command in ('run', 'resume', 'start'):
        if args.event_format != 'snapshot' and not args.events:
            raise ArgumentError('--event-format compact requires --events.')
        from .device_notice import MAX_WAIT, WAIT_ENVIRONMENT
        if not 0 <= args.device_wait <= MAX_WAIT:
            raise ArgumentError('--device-wait takes 0 to ' + str(MAX_WAIT) + ' seconds.')
        # Install steps inherit it; the CLI never blocks long on a locked device unless asked.
        os.environ[WAIT_ENVIRONMENT] = str(args.device_wait)
        if command == 'start':
            if args.authorize_deliveries and not args.confirm:
                raise ValueError('Authorizing delivery at start requires --confirm.')
            bridge = api._project(args.project) if args.output is None else None
            if bridge is not None:
                bridge.checked_results_directory()
            elif args.output.exists():
                raise ValueError('Use a fresh output directory or resume the retained run.')
            from . import activity
            project = api.registry.read()['projects'].get(bridge.key, {}) if bridge else {}
            # Preparing can take minutes and has no saved run yet: other windows see this instead.
            with activity.Record(activity.RUNS, state='preparing', project=project.get('name', ''),
                                 project_id=project.get('project_id', ''), checkout=project.get('root', ''),
                                 operation=args.preset, output=''):
                prepared = api.prepare_preset(args.preset, project=bridge.key if bridge else args.project,
                    run_overrides=assignments(args.run_value) if args.run_value else None,
                    exclude_destinations=args.exclude_destination)
            if bridge is not None:
                from .test_storage import prepare_writer, run_name
                args.output = prepare_writer(bridge.root, bridge.checked_results_directory()) / run_name(
                    getattr(prepared, 'operation', ''))
            if args.authorize_deliveries:
                prepared = authorize_deliveries(prepared)
            updated = report_submodule_update(prepared)
        elif command == 'run' and args.output is None:
            args.output = default_run_output(api, args.plan, args.project)
        warn_undefined_names(prepared if command == 'start' else args.output / 'plan.json' if command == 'resume' else args.plan)
        lock = Lock()
        def event(value):
            with lock:
                emit(dict(cli_schema=API_VERSION, type='event', event=value))
        with cancellation() as cancelled:
            report = run_plan(prepared if command == 'start' else args.output / 'plan.json' if command == 'resume' else args.plan, args.output,
                              confirmed=args.confirm, resume=command == 'resume',
                              retry_failed=not args.no_retry_failed if command == 'resume' else True,
                              approval_identities=assignments(args.approval_identity) if command == 'resume' else None,
                              approve_steps=args.approve_step if command == 'resume' else (),
                              expected_identity=args.expect_identity, engine_review=args.engine_review_identity if command == 'resume' else None, cancelled=cancelled,
                              reconcile=reconciler_for(args) if command == 'resume' else None,
                              event=event if args.events else None, event_format=args.event_format,
                              maintenance=lambda plan: api.storage_maintenance(plan, output=args.output),
                              preset=args.preset if command == 'start' else None)
        summary = summarize_run_report(report, args.output)
        if command == 'resume':
            summary.update(unknown_notice(args.output, summary))
        return dict(summary, **updated) if command == 'start' else summary
    raise ValueError('Unsupported command.')


def default_run_output(api, plan_path, project):
    """A fresh run folder in the project results for a reviewed plan of that checkout."""
    from .models import Plan
    from .test_storage import prepare_writer, run_name
    plan = Plan.load(plan_path)
    try:
        bridge = api._project(project)
    except ValueError as error:
        raise ValueError('Pass --output for the run folder, or --project for the plan\'s registration. '
                         + str(error)) from error
    root = Path(bridge.root).resolve()
    workspace = Path(plan.workspace).resolve() if plan.workspace else None
    if workspace is None or workspace != root and root not in workspace.parents:
        raise ValueError('This plan is not for the selected project checkout. '
                         'Pass --project for its registration, or --output.')
    return prepare_writer(bridge.root, bridge.checked_results_directory()) / run_name(plan.operation)


def main(argv=None):
    with ExitStack() as guard:
        return _main(argv, guard)


def _main(argv, guard):
    command = args = None

    def finish(record):
        emit(record)
        # A failed plan or run keeps its reason in the Manager's own bounded log.
        from .cli_failures import keep
        keep(record, args, directory=getattr(args, 'registry', None))
    try:
        args = parser_for_cli().parse_args(argv)
        command = args.command
        if command not in STDOUT_COMMANDS:
            guard.enter_context(json_only_stdout())
        result = execute(args, ManagerAPI(args.registry))
        status = result.get('status')
        code = ({'passed': 0, 'awaiting_review': 3, 'cancelled': 130}.get(status, 1)
                if command in ('run', 'resume', 'start', 'install-latest', 'send-build', 'install-pending', 'fleet')
                and status
                else 1 if command == 'check-project' and (
                    status == 'failed' or args.strict and status != 'passed') else 0)
        if command == 'tooling':
            code = 0 if result['ready'] else 1
        if command == 'simulator' and 'exit_code' in result:
            code = result['exit_code']
        if command == 'slot':
            # 75 (EX_TEMPFAIL): no slot freed in time, so the command did not run.
            code = result['exit_code'] if 'exit_code' in result else 75
        # Existing registration/planning fields stay at the top level.
        finish(dict(result, cli_schema=API_VERSION, command=command, ok=code == 0))
        return code
    except (KeyboardInterrupt, OperationCancelled):
        finish(dict(cli_schema=API_VERSION, command=command, ok=False,
                  error=dict(code='cancelled', message='Request cancelled.')))
        report_failure(Severity.WARNING, command or 'request', 'Request cancelled.')
        return 130
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        code = 2 if isinstance(error, ArgumentError) else 1
        finish(dict(cli_schema=API_VERSION, command=command, ok=False,
                  error=dict(code='invalid_arguments' if code == 2 else 'request_failed', message=str(error))))
        report_failure(Severity.ERROR, command or 'request', str(error), error)
        return code
    except Exception as error:
        # An unexpected failure still ends with a JSON record and a readable trace.
        finish(dict(cli_schema=API_VERSION, command=command, ok=False,
                  error=dict(code='internal_error', message=f'{type(error).__name__}: {error}')))
        report_failure(Severity.CRITICAL, command or 'request', f'{type(error).__name__}: {error}', error)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
