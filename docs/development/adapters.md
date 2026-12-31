# Adapter contract and ownership

Start with [the runnable project-test walkthrough](adding-project-tests.md) when
connecting a new project. This page is the protocol and ownership reference.

Presets belong to the Manager, not to projects: they are saved in each
registration (`configuration/projects/<name>/registration.json`) and edited in
Choose work or with `build-manager save-preset`. The Manager ignores a
`presets` key in `build-project.json`; declare operations, destinations and run
fields there instead. A delivery preset names a `goal` with
`selected_platforms`, `selected_destinations` and optional `platform_backends`;
a single-operation preset uses `goal: "advanced"` with `platform`, `operation`
and `backend`.

Run-field descriptors may set `workflow_option: true` for a non-secret choice
that applies to validation, delivery and advanced workflows. Guided views place
these controls with validation settings. They use the existing per-preset
`run_overrides` storage. Restoring a preset without a newly introduced workflow
option resets it to its declared default, rather than inheriting a prior preset's
debug override. Projects own the choice's meaning and enforcement.

A field of kind `switch` is a checkbox whose value is `on` or `off`, with a
required `default`. `enabled_when` maps another input's ID to the value it must
hold: until it does, the field is greyed out, says what it needs, keeps its
value and isn't sent to the plan. `unavailable` greys it out for good and gives
the reason. `apple_signing.signed_choice` uses these; see
[builds that can also be unsigned](project-integration.md#builds-that-can-also-be-unsigned).

Set `single_recipient: true` on a `multiselect` field for a delivery route
that accepts one device per run. Both new and retained delivery use the same
picker and send the usual JSON array of device IDs. Choosing another device
replaces the current selection. The manager validates the upper limit for
overrides. The adapter enforces any required recipient and checks provisioning
and eligibility for the specific artifact.

Adapter API 1 returns immutable `Plan`/`Phase` data. Plans declare structured
commands, source identity, dependencies, timeouts, cleanup and owned artifacts.
The headless engine imports neither Qt nor project code. Projects retain their
own interpreters and commonUtils pins, suites, native builders, release gates,
source snapshot policy, app versions, destinations and storage policy.

A plan whose `source` has `selection: working-tree` and a `gitlinks` map is
checked against the checkout: each initialized submodule whose checked-out HEAD
differs from its recorded gitlink is recorded in `plan.adapter.moved_submodules`
as `{path: {recorded, checked_out}}`. Review and the CLI warn about it, because a
capture that reads submodules from gitlinks builds the recorded commit. An
adapter that means working-tree builds to use checked-out submodules captures
them from the checkout instead and records their commits in `gitlinks`.
When Project settings tick submodules for updates, the Manager moves and commits
them before calling `plan` or `journey_plan`, so the adapter captures a checkout
whose pins and checked-out submodules agree; see
[submodule updates](submodule-updates.md).

The manager owns process lifecycle, locking, redaction, generic transports,
profile mechanics, artifact capture and retention mechanisms. Logistics keeps
`logistics_build/build_retention.py` as the single policy owner. No alternate project
cache tree is introduced. Shared API documentation belongs in commonUtils.

An engine result records manager and commonUtils commit/dirty identity alongside
adapter-supplied source/toolchain identity. Native transport acceptance is
separate from portable subprocess tests. VM holds are never bypassed by setup.

## Registration and trusted subprocess bridge

Read this contract after the [architecture overview](architecture.md). To trace a
working integration, follow a consumer's `build-project.json` to its bridge and
adapter; do not import its implementation into the manager. The minimum path is
descriptor → registration → isolated planning request → validated Plan → executor.
Use temporary harmless commands while developing that path, before adding native
builders or delivery effects.

Descriptor discovery validates `platforms`, `operations`, `operations_by_target`,
`backends` and `host_backends` before executing project code. Lists contain unique
nonempty labels; mappings reference declared platforms and supported operations.
An explicit empty list disables a choice. Missing mappings retain API-1 defaults;
host maps retain their existing whole-map override semantics. A malformed field
is reported by its descriptor path. Bridge stdout must contain one JSON object
with `schema: 1` and `result`; write diagnostics to stderr. Invalid responses name
the project/action without echoing private stdout.

The bridge sets `BUILD_MANAGER_DEPENDENCIES=project` in the project subprocess
before its script starts. This keeps both commonUtils/manager import orders on
the project's explicit source roots or interpreter installation. It does not
prepend the manager source root or import the project in the manager process.
Direct adapter tooling must opt into this context before its first import.
Fresh standalone manager processes use manager context and the real manager
submodule. See [Logistics dependency identities](logistics-integration.md#distinguish-the-three-dependency-identities).
Runtime commonUtils provenance records the loaded package rather than assuming
it came from the manager checkout. Plan/Phase and adapter schemas stay unchanged.

Inspection phases may declare `retry_exit_codes` and `retry_delay` (seconds,
default 30). Only those explicitly temporary command failures retry, without a
retry limit; each command retains its bounded timeout. The scheduler releases
workers and resources during the delay, persists the waiting state and attempt
logs, and exposes ready delivery approvals while other recipients wait. Stop
cancels the wait. This policy is restricted to `effect='inspect'` phases;
deployment, upload and publication never gain automatic replay. Keep availability
checks separate from installation, and retain identity/signature/approval checks
immediately before the actual effect. Unused retry fields are omitted from plan
serialization to preserve legacy hashes.

`Phase.work_class` names the host-wide work class a step queues in
(`scheduler.CLASSES`, or `none`); empty infers one from its argv. See
[work classes](project-integration.md#work-classes). Each step's result records
the class it queued in as `work_class`, and the seconds it waited for that and
its resource slots as `queued_seconds`; `build-manager status` shows both, with
the step's `peak_load` and whether it was `starved`. A step whose Manager tool
took over its slots (see [waits outside this Mac](scheduling.md#waits-outside-this-mac))
also records `owns_slots`, `slot_wait_seconds` (queued to take them back) and
`idle_seconds` (holding none).

Every step records the host load it ran under in `host_load`: the core count
and the one-minute load average at its start, its peak and its mean, sampled
every 5 seconds (`build_manager.host_load`). A step that times out while the
mean load reached 1.5 per core is marked `starved`, and its error says it was
most likely starved of CPU rather than stuck. A starved `build`, `test` or
`inspect` step is retried once, after the load falls to 1 per core, waiting at
most 30 minutes. The first attempt's log is kept as `<step>.starved.log`, and
the retried result records it under `starved_retry`. Other effects are never
retried. Windows has no load average, so its steps record none.

Device install phases (`effect='deploy'`, `kind='device'`) may declare
`not_performed_exit_codes`. When the started command exits with one of them,
its own tool has proved that the device took nothing, for example because it
stayed locked. The step is then recorded as `failed` with `retryable` and
`not_performed`, not as `unknown`. It runs again on resume, and `retry-device`
offers it with a warning that nothing was installed. Any other failure of a
started external step stays `unknown`. No other phase may declare the field,
and an empty value is omitted from plan serialization.

### Storage actions

Adapters that declare `storage_inventory` report explicitly owned entries using
their existing `group`, `name` and `path` values and protection information.
Presentation labels can identify entries as caches. The manager accounts for
entries the adapter actually returns and uses `delete_storage` with the existing
group/name selections when the adapter declares deletion support. Adapters own
the candidate paths, retention policy and live deletion guards. If the adapter
supports `enroll_storage`, it also owns validation and enrollment of explicitly
chosen disposable locations. See [storage management](storage-management.md).

### Test evidence folders

Put new runs in `tmp/build-manager/runs` and other evidence in `tmp/evidence`;
see the [checkout folder layout](project-integration.md#checkout-folder-layout).

The storage dialog lists saved runs in the descriptor's `results` directory and
the [registered results layout](project-integration.md#preserve-history-when-changing-a-result-directory).
Projects can declare a `test_evidence` list of checkout-relative folders, such
as `tmp/evidence`, to include older saved runs, loose logs, screenshots or recordings, and
unstructured evidence folders. Declare only generated evidence folders. The
manager inspects direct entries, and runs one topic folder down (such as
`tmp/test-results/<topic>/<run>`), which History and storage list as runs of
their own. It requires matching plan and result records for
runs, and refuses linked locations. A direct folder without run records is
removed whole by **Remove bulky files**. A `.keep` pin, a workflow hold, an
active, held or unknown nested run, or a file written within one day protects
it. Loose files have the same one-day age guard. Declared results roots are
never listed as evidence folders, with one exception: the Manager-owned
`tmp/build-manager/runs/` holds only runs and command workspaces, so any other
folder there is listed as **Not a saved run** and removed whole under the same
guards. A folder there with a `supervisor.lock` or `plan.json` but no result is
a run that is starting and stays protected. Test evidence deletion is manual.

Bulky files are `.apk`, `.aab`, `.ipa` and `.zip` installers, logs (`.log`,
`.jsonl`, `.stderr`), screenshots and recordings. An evidence entry that is
itself a checkout is protected. A nested `.git` directory, such as a dependency
a build cloned and patched inside a copied tree, is checked with Git: the entry
stays protected when that clone has a stash or a commit that no remote-tracking
branch or tag reaches, when `.git` is a file linking a worktree, or when Git
cannot read it. A commit also counts as backed up when a remote of the clone is
an existing folder on this Mac whose branches, tags or HEAD reach it. Source
snapshots clone the checkout and its submodules from their folders and check out
detached pins that no remote-tracking branch names. Uncommitted changes in such a clone do not protect it, since
builds patch dependencies in place.

### Opt-in test infrastructure recovery

`Phase.infrastructure_recovery` opts an explicit `effect='test', kind='test'`
unit into one infrastructure recovery per target per run. Existing adapters do
not opt in automatically. The manager owns supervision, deadlines, admission,
evidence and replay limits; the trusted adapter supplies isolated probe and
repair commands using the appropriate lifecycle/transport APIs. It must define
a repeatable test boundary and verify ownership and worker state on that platform.
This contract does not add platform-specific repair commands to existing adapters.

The policy requires the fields in this example. An adapter can also set
`backoff_seconds` to a nonnegative delay shorter than `timeout`. Its default is
zero. The Manager holds the same resource during the delay and counts it
against the shared recovery deadline. Cancellation during the delay stops repair.

```python
infrastructure_recovery = {
    'environment': 'android',  # 'ios' or 'vm' are also supported
    'target': owned_target_identity,
    'resource': target_resource,
    'safe_to_repeat': True,
    'probe': [project_python, runner, 'probe-test-environment'],
    'recover': [project_python, runner, 'recover-test-environment'],
    'inputs': {absolute_prepared_app_path: prepared_app_sha256},
    'timeout': 120,
}
```

Declare `{target_resource: 1}` in the phase's resources, with capacity one in
the plan. All recovery policies for the same environment/target must use the
same host-wide resource name. The lock remains held through both test attempts,
diagnosis, repair and readiness. Choose a resource identity shared by every
consumer of that target. Declare all prepared inputs needed to bind the repeat
to the same app/payload; the manager checks their SHA-256 before the first test,
before repair and before repeating. Inputs cannot also be declared test outputs.
The test runner must write fresh declared reports for each attempt, using
absolute output paths. Symlink and hard-link aliases of prepared inputs are
also forbidden as test outputs.

The probe is read-only. It exits zero and writes **only one JSON object** to
stdout (maximum 64 KiB), with no stderr output because the supervisor captures
both streams in the same log. Example evidence for a confirmed stopped environment:

```json
{
  "schema": 1,
  "target": "exact-target-identity-from-the-plan",
  "state": "stopped",
  "failure_kind": "infrastructure",
  "owned": true,
  "exclusive": true,
  "worker_stopped": true,
  "held": false,
  "stage": "boot",
  "signature": "simulator boot timeout",
  "last_healthy_transition": "device created",
  "runner": "local-test-runner"
}
```

`state` is `ready`, `stopped`, `disconnected`, or `unknown`. Only `stopped` and
`disconnected`, with `failure_kind='infrastructure'`, permit repair. The probe
must distinguish an app crash from an environment failure using retained test
and platform evidence. A transport timeout, missing job handle, or missing app
result alone does not prove that the guest or worker stopped. Reconcile remote
worker/receipt state first. Known JUnit or streamed test failures, and incomplete
local process cleanup, prevent automatic repair/replay even if a probe would
otherwise authorize it. Unknown ownership, live workers, held VMs and personal
devices must never yield the affirmative proof above.
The optional `stage`, `signature`, `last_healthy_transition` and `runner` fields
hold up to 256 printable characters each. Record the last verified transition,
such as device creation, app launch or suite completion. Supply a non-secret
runner identity. A collection timeout after suite completion belongs to the
collection stage. A compiler error or app crash can be reported with
`failure_kind` set to `compilation` or `app-crash`. Those classifications
end the attempt even when the target has also disconnected.
Reported streamed crashes, failures and timeouts remain recovery vetoes even
when a later final report omits them; the result retains those observations.
For these opted-in test units, a successful command exit that contradicts a
reported failure also remains a failure, including on the repeated attempt.

Hooks receive `BUILD_MANAGER_RECOVERY_TARGET`, `BUILD_MANAGER_RECOVERY_ACTION`
and `BUILD_MANAGER_RECOVERY_FIRST_LOG`. The last variable identifies the original
test attempt's redacted log in this run. The action is `probe`, `restart` for a confirmed
stopped target, or `reconnect` for a disconnected target. Repair must recheck
ownership, holds and worker state immediately before mutation and honor the
requested action. Reconnect must not reset a running guest. Restart must use
the owned lifecycle; it must not rebuild the app, reset global simulator/ADB
services, adopt a different device, or touch a personal/held VM. The post-repair
probe must prove `ready` with the same ownership and worker guarantees. No test
starts until that succeeds. Each hook runs through normal cancellation, process
cleanup and redaction; all hooks share the policy timeout (1–600 seconds).
The repeated test has the original phase timeout and exact command/environment.

Each test attempt and hook retains a separate log and artifact directory under
the run's `infrastructure-recovery/`. The result's `recovery` object includes
attempts, checks and status. Compact CLI status includes their timestamps,
elapsed seconds, exit codes, timeout limits for timed-out commands and relative
log paths. `process_cleanup` records the local supervisor's cleanup outcome.
For a remote guest, the adapter separately proves worker retirement and
resource cleanup. Hooks carry an `operation` label and successful
probes retain their evidence in `proof`. Hosted adapters can include these facts
in the job summary and upload the run directory with its nested logs.
Admission is persisted before repair; a supervisor
restart cannot reset the target budget. An interrupted admission requires
inspection and a new run. If supervision stops inside repair, readiness or the
repeat, the journal identifies the in-flight log and previously completed checks.
The interrupted operation has no verified exit code. A completed journal can reconcile an interrupted
budget update without running commands again; restored successful phase evidence
rechecks the prepared inputs. Malformed records fail closed. A successful repeat remains `status='passed'`, with
`recovery.status='recovered'` and the visible result “Passed after infrastructure
recovery.” A failed repeat stays failed, and later recovery-enabled phases on
that target are skipped; unrelated targets can continue. Recovery-enabled phases bypass test
evidence caching so retained recovery state cannot be hidden by a cache hit.
Unused policy fields are omitted from serialization to preserve legacy hashes.

Portable contract coverage lives in `test_infrastructure_recovery.py`; it uses
harmless subprocesses and synthetic ownership evidence. Actual emulator/VM
health classification and repair still require adapter integration and separate
native acceptance with explicitly authorized test environments.

A tracked `build-project.json` declares schema 1, adapter API 1, stable project ID,
name, interpreter (a checkout-relative path or mapping by `sys.platform`), bridge
script and capabilities. Inspection parses JSON only. Registration IDs distinguish
two checkouts of the same project; remove registration never deletes project data.
The registry lives in the operating system's private application-config directory.
Moved paths require Locate. Registration authorizes the checkout, including
existing registrations and descriptor updates; Locate retains that authorization.
Descriptor validation and project identity checks still apply.

Adding a project authorizes its adapter code without an additional approval dialog.
Registration is not a sandbox: adapters can execute arbitrary project code. They run under
the declared project interpreter, with manager PYTHONPATH/PYTHONHOME removed, and
exchange schema-1 JSON over stdin/stdout. The manager never imports project modules
or replaces a project's commonUtils pin. The bridge exposes plan/settings/save/
verification actions explicitly. Missing interpreter and API errors are repairable.

Requests also include `settings_profile`, a private per-registration path under
the manager configuration directory, and `manager_checkout`, the active manager
source root. Plan, journey, verification and retained-delivery requests also
carry `manager_python`, the Manager's interpreter, or `null` when it is frozen.
A retained-delivery request also carries `saved_run` when the run's records can
be read: `status`, `outcome`, `build_passed`, `failed_steps` and `plan_identity`.
`build_passed` is true when every required step that is not a delivery passed
(`delivery_steps.build_passed`), so an adapter can accept a run that missed only
a device install, its device's ready check or an upload instead of requiring
`status: passed`. A delivery step has effect `deploy`, `upload` or `publish`, has
kind `connection` (a device ready or unlock check), or is listed in the journey's
`destinations.*.steps` or `destinations.*.recipients.*.steps`. Everything else is
part of the build, whatever Review section shows it: a failed delivery-tool set-up
such as `firebase-cli` (effect `build`) or a failed `dispatch` of hosted checks
still makes `build_passed` false, and so does a failed code check (effect
`inspect`). `outcome` is the report's, or, for a run saved before reports recorded
pending installs, the one its plan gives (`install_pending` when those installs
are all the run missed).
Adapters may use the profile path for local persistence and the checkout for
dedicated-machine discovery. Adapters own legacy-profile migration
and must preserve explicit overrides. Requests also include `tools_directory`, a
per-user cache path for the project ID (`~/Library/Caches/BuildDeploymentManager/tools/<project_id>`
on macOS, `$XDG_CACHE_HOME` on Linux and `%LOCALAPPDATA%\Cache` on Windows).
Use it for re-downloadable toolchains such as SDKs, compilers, CLIs and wheels, so
worktrees share one copy and checkouts stay lean. The operating system may clear it,
so keep counters, settings, run state and evidence elsewhere and reinstall missing
tools through the tooling action. Phases that run outside a bridge request can call
`build_manager.registry.project_tools_directory(project_id)`. These optional context
fields do not change the API-1 action values or authorize VM mutation.

Accounts, test machines and devices are Manager-wide (`shared_resources.py`,
`configuration/shared-settings.json`, `configuration/devices/`). A settings row
still holds a plain value, such as a credential path, Firebase project ID or VM
UUID; Project settings offers the Manager's matching entries beside it. Rows named
`auth.testflight_reference`, `auth.key_reference`, `auth.google_play_reference`,
`auth.github_reference`, `firebase.project_id`, `vm.windows`, `vm.fedora` and
`vm.fedora_container_host` are matched by name. Other rows opt in with
`"shared": "<accounts|machines>:<provider or kind>:<attribute>"`, for example
`"machines:windows:uuid"`.

`auth.key_reference` replaces the key file of the account in
`auth.testflight_reference`, so the two must be one key.
`app_store_connect.key_pair_problem` names a pair whose Apple-named key file
(`AuthKey_<ID>.p8`) is for another key ID than the account file's `key_id`.
check-project and Project settings report it. A key file not named for its ID
can't be checked this way and is accepted.

Settings rows may declare `visible_when` as a mapping from field names to expected
text values. The editor evaluates these conditions against unsaved inputs and
combines them with search filtering. Hidden values are retained when saving.

Use `build-manager add PATH`, `list`, `inspect REGISTRATION`,
`select REGISTRATION`, `locate REGISTRATION PATH` and `remove REGISTRATION`.
`trust REGISTRATION` remains a compatibility command; it is no longer required.
Runs, `set-results-layout`, storage maintenance and evidence cleanup accept
descriptor changes made after registration. They still check the project ID
and checkout-relative result paths, and storage refuses an untrusted registration.
`build-manager plan --project REGISTRATION --operation OP --target TARGET
--backend BACKEND --output PLAN` provides headless parity. Run saved plans through
`python -m build_manager`. GUI checkout switching is disabled while work is active;
selections are stored per registration. Source and destinations remain in each plan.

Optional `test_suites` metadata provides applicable named suites in the guided UI;
the selected ID is forwarded through the isolated plan bridge and retained in
adapter identity. The headless planner accepts the same selection with `--suite ID`.
Projects must honor the selection and emit declared `junit`
artifacts for individual case visibility. See the [test organization contract](test-organization.md)
for schema, suite layout, reporting and release-gate adoption requirements.

Optional [journey schema 1](journey-contract.md) adds a single multi-platform
planning request and explicit platform/destination evidence. The GUI and
`build-manager journey` share this contract. Older adapters retain their original
single-platform path; independently prepared plans are never silently merged.


## Isolated guest tool preparation

`build_manager.guest_tools` owns transport-independent preparation programs.
Projects supply every tool/runtime pin; these helpers import no project or Qt code.
`linux_parameters(uv_version=..., python=...)` validates the data consumed by
`LINUX_BOOTSTRAP`. Run that program through the existing owned guest transport as
`python3 -c PROGRAM OWNED_WORKSPACE JSON_PARAMETERS`. It creates a bootstrap venv,
installs the selected uv and creates the isolated project interpreter. Failures
stop before later preparation commands; existing per-command budgets remain.

`windows_parameters(token, tools, python=..., guest_architecture=...,
python_architecture=...)` validates uv/Git HTTPS GitHub archive metadata and
runtime selectors. Supply its result as structured values to the existing
PowerShell transport running `WINDOWS_PREPARE`. The program checks the interactive
account, selected architecture, ownership token and unused workspace; verifies
archive SHA-256 before extraction; then creates the isolated interpreter and
returns the existing preparation receipt. It does not change global PATH or
reuse an unowned workspace. Each preparation owns a fresh `bm\<token>` tool
workspace in Common Documents, about 1.7 GB, which operation cleanup keeps for
that receipt's later operations. Once the new workspace is complete,
`WINDOWS_RETIRE` removes the older ones it supersedes. The two newest stay, and
so does any workspace used within a day, one whose marker does not name its
folder, one with `active.json` or an uncollected `source-`, `reports-`,
`environment-`, `plan-`, `operation-`, `cancel-` or `evidence-` entry, and one
with a file another process holds open. Links inside are removed as links, and
the marker goes last. The receipt lists `retired_workspaces`; a retention
failure is recorded as `retention_error` and never fails preparation. The programs must run only in an explicitly selected
guest under the existing ownership/cleanup lifecycle.

Projects still select guests, archives, interpreter versions and test suites,
retain receipts and collect evidence before cleanup. Preparation is not native
acceptance. First-boot guest provisioning (`vm_bootstrap`) remains a distinct
stage, with its own interpreter and machine-creation lifecycle. Portable tests
execute Linux bootstrap commands through a mocked subprocess boundary and check
Windows parameters/guards; they do not establish native PowerShell execution or
successful downloads in a real guest. Workspace retirement was accepted natively
in the ARM64 Windows guest on 2026-12-22 against a sandbox of fixture workspaces.


## Interactive deployment compatibility commands

`deployment_commands.Command` carries explicit argv, cwd and optional environment
values. `CommandStep` adds a display label. `run_sequence(steps, starting=...,
continue_after_failure=...)` runs them in order with inherited terminal input.
The default stops at the first failed child; a caller may ask the operator
whether to continue. Its returned failed steps remain failed even if later
commands succeed. Launch errors, input errors and interruption propagate; no
command is automatically retried. `confirmation_input(prompt, marker=...)`
retains the caller's newline-delimited JSON prompt protocol and returns its
literal answer.

This small compatibility path supports existing interactive launchers. It is
separate from the evidence-producing executor, which deliberately uses closed
stdin. It does not grant release acceptance, approve uploads or merge legacy
commands into reviewed plans. Keep artifact verification, signing, devices and
provider eligibility in the project or its declared plan.

The optional Qt module `deployment_commands_ui` supplies `CommandPanel`.
Its policy supplies a fixed set of `CommandAction` keys, `command(action, target)`,
`inventory(text)`, `logs(action)`, `hint`, `confirmation_marker` and
`confirmation_title`. Inventory returns `CommandInventory` with generic
`CommandTarget` labels/values, summary and errors. The panel retains a selected
unavailable target rather than silently choosing a replacement, rebuilds process
environment overrides for each start, decodes streamed UTF-8 across chunk
boundaries and asks before sending a confirmation answer. Malformed requests
are declined and mark the operation failed. Discovery errors remain failures.

Connect `busy_changed` to the surrounding manager controls and call
`set_external_busy` for manager activity. The containing window must refuse to
close while either path is busy. Policy label changes can use `refresh_labels`;
no interpreter, module, platform, group, signing choice or automatic discovery
command is inferred by the panel. Headless imports do not load Qt or a consumer.

Portable second-project fixtures use real harmless subprocesses for ordering,
terminal input, split UTF-8 prompts, Yes/No decisions, malformed prompts, failed
starts and target retention. Native macOS Qt checks exercise the same process
contracts. Neither establishes physical installation or provider acceptance.


## CPython mobile preparation

`cpython_mobile` supplies verified upstream archive extraction/source checking,
pinned offline wheel caches, host-interpreter resolution, Android/iOS compiler
preparation and prepared-receipt validation. Callers supply explicit CPython and
wheel pins, artifact-relative paths, host configure arguments and target choices.
No consumer is imported, no sibling checkout is discovered and headless imports
require only the standard library plus manager modules.

`prepare_android` and `prepare_ios` accept `command(argv, cwd, timeout)`,
`prepare_source(cache, pin)` and `prepare_wheels(cache, download=...)` callbacks.
These let projects select their pins and retain owned process cancellation.
The latter two can wrap `source` and `runtime_wheels`; neither callback selects
payloads or grants acceptance. iOS also accepts the caller's `tree_digest` and
`current_toolchain`, preserving its existing framework identity format.
`validate_ios` checks the recorded revision/archive, toolchain and framework.
Android reuse checks revision/archive/version/target plus host/library hashes.
Changed receipts fail for inspection rather than silently rebuilding.

Preparation uses the supplied cache and existing `mobile-runtime.lock` beside it.
The historical archive, `manager-wheels`, `prepared-manager.json` and
`prepared-manager-ios.json` names remain compatible. No default storage hierarchy
or retention policy is introduced. Compiler setup temporarily updates the process
environment and restores it even on interruption; invoke preparation serially
inside its owning worker, not concurrently from application threads. Projects
retain supported host checks, SDK/OpenSSL choices and storage lifecycle.

`cpython_testbed.prepare_ios` clones the upstream fixture, applies a supplied
adapter, copies a supplied payload and passes explicit arguments to upstream's
`update_test_plan`. `modernize` accepts scene class/source, deployment minimum
and caller adapter checksum; it preserves upstream XCTest setup and refuses
unexpected scene/delegate/project structure. Its receipt records before/after
hashes plus caller and manager adapter checksums. `scene_source` supplies the
reusable Objective-C scene implementation. `normalize_log` removes the upstream
iOS system-log prefix while preserving Unicode and other output.
`ios_build_command` and `android_test_command` return structured commands for
explicit devices; `install_payload_wheels` uses only the supplied cache and
requirements with `--no-index --no-deps`.

Projects own payload composition, dependency/version policy, suite arguments,
manifest/platform/case verification and acceptance, and simulator/device leases
and cleanup. Prepared caches and successful build commands are not native test
evidence. Portable tiny-archive/fake-compiler/testbed fixtures cover cold/reused
preparation, invalid hashes, changed artifacts/toolchains, cancellation and
caller-selected arguments. Consumer tests must verify retained acceptance and
owned cleanup; real native runtime acceptance remains a separate check.

`AppleSimulators.boot` starts the supplied UUID once and waits up to 180 seconds
for `simctl bootstatus`. If that inspection times out, it rechecks inventory and
repeats only `bootstatus`, once with a 30-second limit, for the same uniquely
identified device in `Booted` state. Readiness requires a successful command
exit; partial output or inventory alone cannot satisfy it. A second timeout or
any other state remains a failure. Caller-owned leases and cleanup are unchanged.

Callers can opt into initial boot-request timeout reconciliation with
`boot(device, name=expected_name)`. They must obtain both UUID and expected name
from validated project-owned lease metadata or their freshly created device.
The SDK checks that exact UUID/name before boot and during every subsequent
observation. If the initial `boot` RPC times out, it observes only `Booting` or
`Booted` for at most 30 seconds, with inventory requests bounded to five seconds
or the remaining observation budget. It then requires a successful normal
`bootstatus -b` command before returning. No second boot or device creation is
performed. Ownership loss, missing/duplicate identity, other states, expired
observation, inventory errors or readiness failures propagate the original boot
timeout. Unnamed callers retain their original initial-timeout behavior.
This portable contract requires separate exact-source native acceptance.

### Simulator ownership ledger

Create project simulators only through `AppleSimulators.create`; never call
`simctl create` from a project script. `create` reserves a record in the
Manager's simulator ledger before `simctl create` runs, then adds the returned
UDID. A record holds the project ID and name, UDID, device name, purpose
(`disposable` unless the caller passes `purpose=`), device type, runtime and
creation time. `remove` drops the record only after `simctl delete` succeeds or
the exact device is already gone. A refused ownership check keeps it.

- If simctl reports a failed create, the record is dropped.
- If the outcome is uncertain, such as a timeout or an unreadable UDID, the
  record stays pending under the device name. `remove(udid, name)` releases it.
- If the ledger cannot be written, `create` raises before simctl runs. A ledger
  error after a verified delete is only a warning: the device is already gone.

The bridge sets `BUILD_MANAGER_PROJECT_ID` and `BUILD_MANAGER_PROJECT` for adapter
processes. The executor sets `BUILD_MANAGER_PROJECT` to the plan's project for
run phases. `AppleSimulators()` reads these by default. Pass `project_id=` or
`project=` to override them. Callers outside the Manager are recorded as
unattributed. When an adapter accepts **Adopt disposable simulator…**, the
bridge records the adopted UDID too. The ledger only records; it never creates,
boots, erases or deletes a device.

Command projects and agents without a Python bridge use
[`build-manager simulator`](../user/cli.md#manage-project-ios-simulators)
(`list`, `lease`, `create`, `adopt`, `delete`), through `ManagerAPI`. `create` and
`adopt` need an explicit `--project`. `delete` needs `--confirm`, a ledger
record and the record's exact name.

The ledger is `simulators/ledger.json` under the host's default application data
folder, guarded by `simulators/ledger.lock`. Simulators belong to the whole Mac,
so a different `--registry` shares the same ledger.

### Shared simulator leases

Tests that need a simulator of some device type and runtime, but no state of
their own, borrow one from the Manager instead of creating a disposable device
per run:

```python
from build_manager.apple_simulators import AppleSimulators

with AppleSimulators().lease(family='iphone') as lease:   # or device_type=, runtime=
    run_tests(lease.udid)
```

Project tooling on its own interpreter does not import the Manager. It asks the
running Manager's command instead. Every phase the executor runs gets
`BUILD_MANAGER_CLI`, the `build-manager` launcher beside the Manager's
interpreter, unless the phase sets it itself:

```sh
"$BUILD_MANAGER_CLI" simulator lease --family ipad --purpose "XCTests" -- \
    xcodebuild test -destination "platform=iOS Simulator,id={udid}" ...
```

Tooling that needs the device for a stretch of its own code holds the lease
instead: `simulator lease --hold` prints the lease as one JSON line (`udid`,
`name`, `device_type`, `runtime`, `erased`) and keeps it until its stdin reaches
end of file. Start it with a pipe for stdin, read the line, use the device, then
close the pipe and wait for the command to exit. If the borrower dies, the pipe
closes and the Manager still resets the device.

By hand, set `BUILD_MANAGER_CLI` to the Manager checkout's
`.venv/bin/build-manager`. Tooling without it should say so and stop, rather
than fall back to Xcode's default simulators. Projects that run against a
pinned Manager snapshot reach the running Manager this way too, because the
snapshot can predate leases.

Every phase also names the revision its plan captured, since a captured source
has no `.git` and Git run inside it finds the live checkout around it. Stamp
build information from these instead of `git describe` or `git rev-parse`:
`BUILD_MANAGER_SOURCE_COMMIT` (the full commit), `BUILD_MANAGER_SOURCE_DIRTY`
(`1` when the captured paths differ from that commit, else `0`),
`BUILD_MANAGER_SOURCE_DESCRIBE` (`git describe --tags --always`, ending in
`-dirty` when dirty) and `BUILD_MANAGER_RELEASE_TAG`. Each is set when the plan's
`source` records `commit`, `dirty`, `describe` or `release_tag`: command projects
record the first three from their checkout's `HEAD`, and adapters that capture
another revision record it in their plan's `source`. A missing variable means
the plan did not record that value, never the live checkout's.

Every phase also finds the same host tools, however the Manager was started.
The Manager pins and installs two in its shared tools folder, and puts each first
on `PATH`, so a Homebrew or other copy is only a fallback and an upgrade there
never changes what a gate runs:

- Node (`build_manager.firebase_tools.NODE_VERSION`), from nodejs.org and checked
  against its SHASUMS256 entry, also named by `NODE`.
- Rust (`build_manager.host_tools.RUST_VERSION`, minimal profile, with the
  `RUST_TARGETS` cross targets such as `aarch64-apple-ios`), installed by a
  checksum-pinned `rustup-init` and named by `CARGO_HOME` and `RUSTUP_HOME`.
  rustup checks each toolchain package against its signed manifest.

`ANDROID_HOME` and `ANDROID_SDK_ROOT` name the installed Android SDK, and
`JAVA_HOME` a JDK: the host's own values, else the standard SDK folder,
`/usr/libexec/java_home` or Android Studio's bundled JDK. A step's own
`environment` still wins. Each step's result records which copy of each managed tool it ran
(`host_tools.node`, `host_tools.rust`: path, version and whether it is the
Manager's), and its card names them, also on steps without tests. `build-manager tooling --shared` reports these tools, and
`--shared --update --confirm` installs the pinned ones that are missing; the SDK
and JDK are only found, never installed. To pin another tool, add a
`ManagedTool` to `host_tools.MANAGED`.

A project whose steps need a pinned tool declares it in `build-project.json`:

```json
{ "host_tools": ["rust"] }
```

The names are `host_tools.NAMES` (`node`, `rust`). Plans record them in
`plan.adapter.host_tools`. Before each step, the Manager installs any that is
missing at its current pin, so a pin bump in the Manager is installed by the
next run that needs it; nothing downloads when every declared tool is ready.
An install is written at the top of that step's log and recorded in its
`host_tools_installed`. Concurrent runs wait for one another's install. A
download failure, such as an offline host, or a failed checksum fails the step
with the reason; nothing unverified is used. Undeclared tools are never
downloaded during a run.

Phases also inherit the host's build tools from PATH, such as Homebrew's
`ccache`, `cmake`, `ninja` and `pkg-config` (`host_tools.BUILD_TOOLS`). A
package-manager upgrade can replace a library one of them links, leaving it
installed but unable to start; builds then fail with only compile errors. Each
phase therefore runs `--version` on each one found, with a 5-second timeout,
cached for five minutes. A tool that fails is recorded in the step result under
`host_tools.broken` with its error and fix (`brew upgrade <formula>`, or
`brew reinstall` when it is current), and the step's card warns.
`tooling --shared` reports the same probe as status `broken`. A broken `ccache`
is bypassed: `CCACHE_DISABLE=1` cannot help a binary that never loads, so the
shared tools folder's `shims/ccache`, which runs its arguments unchanged, goes
first on PATH and builds use the plain compiler. The shim is never removed,
because a build configured while ccache was bypassed keeps its path. A CMake
build folder configured earlier may still name the real ccache by path;
reconfigure it.

Every phase also gets `BUILD_MANAGER_VM_HOME`, the running Manager's checkout.
Its `VM/` folder holds the ownership receipts of the dedicated Linux and Windows
test machines. A pinned snapshot has no `VM/` of its own, so `build_manager.vm`
reads the receipts there: that is how a step can resume the Manager's own
suspended test machine, for example after the host restarts. Guests without a
receipt there are still never resumed or adopted. A start or resume that Parallels
cancels is asked again with a backoff, unless the guest's `parallels.log` shows an
unrestorable suspended state; that raises `vm.ParallelsRestoreFailed` with the reason
and the way to discard the state.

`simulator_pool.SimulatorPool` keeps up to `capacity` simulators per
(device type, runtime) profile. The default capacity is the Manager's
per-platform [test worker](project-integration.md) limit, so a phase that
reserved N workers can hold N leases without waiting. Each slot is one
simulator named like `Shared · iPhone 17 · iOS 27.3 · 1`, recorded in the
ledger for `Shared simulators` with a `pool` field. It is created on first use
and reused afterwards. If it was deleted outside the Manager, its record is
released and a new one created.

- A slot is held by an exclusive lock under `simulators/pool/`, which the OS
  releases when the process dies. A lease file beside it names the project,
  purpose, PID and start time; `simulator list` shows it as `active` or
  `interrupted`.
- A lease boots the device and yields a `Lease` with `udid`, `name`,
  `device_type`, `runtime`, `slot`, `erased` and `environment()`. It waits up to
  `timeout` seconds for a free slot and raises `TimeoutError` after that.
- Leaving the block, even through an exception, uninstalls every app in the
  device, resets its keychain and shuts it down. It erases instead when
  left-over app copies reach 1 GiB. Only a successful reset removes the lease
  file.
- The next lease erases the device first when a lease file remains (a killed
  run or a failed reset) or when the device was not shut down.
- A `fresh=True` lease is erased before and after. Use it for tests that change
  device-wide settings, such as appearance, content size or a Duo pose, so the
  next borrower does not inherit them.
- Without a device type, `family` (`iphone`, `ipad`, `duo`) picks the newest
  plain model the runtime supports. Without a runtime, the newest available iOS
  runtime that supports the device type is used. Pin a runtime when the project
  pins one, so leases share devices instead of each project landing elsewhere.
- `simulator delete` refuses a shared simulator while a lease holds it.

Keep project-created simulators (`create`) for devices whose state must
survive between runs, such as one a person reviews by hand. Never install
project apps on Xcode's default simulators: nothing resets them, and they show
in Bulk clean up as Xcode defaults to erase.

## Boundaries when adding another project

Keep generic execution, subprocess ownership, result/review UI, presets, retained
history, artifact verification, transports, provider clients and lease/pruning
mechanics here. Keep portable persistence, resource/index behavior and toolkit
primitives in commonUtils. A project supplies its adapter/descriptor, source and
privacy rules, interpreters/dependency pins, test inventory, native builders,
package/signing/version rules, release gates, recipients and storage policy.
Use an existing manager primitive before copying it into a new project.

`native_commands.command(argv, cwd, timeout, stdout=..., stderr=..., check=...,
failure=...)` supervises a synchronous POSIX session, always retiring descendants
on success, failure, timeout or interruption. It returns the exit code when
`check=False`. The caller retains its tool arguments, log paths and error policy.
This small API is POSIX-specific; Windows plans retain the executor's job owner.

`dependency_sources.verify(checkout, pin, pinned_source=False)` verifies an
explicit manager commit and its real pinned commonUtils submodule. `archive`
accepts that checkout/pin, `zip` or `tar`, and a supplied disposable workspace.
It prepares exact committed sources without private/untracked host files or
resetting the host checkout. The caller owns pin selection, transport and scratch
cleanup; this module creates no independent cache hierarchy. Initial dependency
bootstrap may remain a small project entry point because the manager cannot be
imported before it is installed.

## Explicit cross-consumer acceptance

`python -m build_manager.consumer_acceptance plan --config CONFIG --output NEW_DIR`
prepares an ordinary manager plan from schema-1 JSON. `baseline` is an explicit
shared Git checkout. Each entry in `checks` declares a unique `id`, consumer
`root`, absolute `interpreter`, argument-array `argv` after that interpreter, and
optional `environment`, `shared`, required `branch` and `distributions` metadata.
No sibling checkout, environment, dependency or branch is automatically selected.
For example, a caller-owned local configuration can contain:

```json
{
  "schema": 1,
  "baseline": "/explicit/shared-checkout",
  "checks": [{
    "id": "consumer-portable",
    "root": "/explicit/consumer-checkout",
    "shared": "/explicit/consumer-checkout/Lib/shared",
    "interpreter": "/explicit/consumer-checkout/.venv/bin/python",
    "argv": ["-m", "unittest", "discover", "-s", "tests", "-p", "test_shared*.py"],
    "environment": {"QT_QPA_PLATFORM": "offscreen"}
  }]
}
```

Use trusted project-owned test commands; labels do not sandbox adapter code or
certify native behavior. The prepared plan records baseline/consumer/shared
working identities and each interpreter's OS, version, architecture and requested
package metadata. Run it through `python -m build_manager NEW_DIR/plan.json
--output NEW_DIR/run`. Ordinary execution owns logs, failures and cancellation.
Source/environment verification runs before tests and again after all attempts,
including failed tests. Modified input captures, checkouts, required branches or
interpreters require a fresh plan. A failed check remains failed even when final
identity verification succeeds. Output and retention remain caller-owned.

Consumers can expose an explicit candidate-library test hook. Such a check is
separate from installed/pinned acceptance: it must preserve the consumer namespace
and report the actual candidate source. This planner never updates a pin,
submodule or subtree, and portable compatibility never implies release acceptance.

## Optional tooling bootstrap before adapter imports

Declare `tooling_status` and optionally `tooling_update` in `adapter_actions`.
Dispatch these API-1 actions in the project's bridge using standard-library code
**before** importing project modules, the manager SDK or Qt. The bootstrap error
handler must also work without those packages. `tooling_status` receives `{}`;
`tooling_update` receives `{"confirmed": true}` and must reject absent confirmation.
Both return:

```json
{"ready": false, "status": "needs_update", "message": "Actionable project diagnostic", "declared_revision": "project-pin", "environments": [{"name": "desktop", "interpreter": "/project/.venv/bin/python", "ready": false, "installed_revision": "", "source_checkout": ""}]}
```

`status` is `ready`, `needs_update` or `blocked`, with `ready` true exactly for
`ready`. Environment names are unique; a ready result requires every reported
environment ready. Additional metadata may be added. Report tooling provenance,
not credential values or credential-file paths.

The project resolves its declared dependency, owns immutable source acquisition,
checks every required project interpreter, and decides which explicitly enrolled
environments may be repaired after locked synchronization. It must return a
blocked result rather than mutate an in-flight environment. No ordinary end-user
app launch implicitly authorizes manager installation. Installer child ownership,
deadlines and cleanup remain project policy. The manager omits its running
`manager_checkout` metadata for these two actions; bootstrap code must never use
an arbitrary supplied checkout instead of the declared pin, including requests
from older managers. Never pull or reset a developer checkout for repair.

`ManagerAPI.tooling_status(project)` and `update_tooling(project, confirmed=True)`
validate the optional protocol. The CLI and **Project settings… → Project tooling…** expose
the same route. Existing adapters and command-only projects require no changes;
unsupported actions fail without invoking a guessed installer. When the configured
project interpreter is absent, only these declared tooling actions may use the
running manager's absolute, existing, non-frozen `sys.executable` with `-I -B`.
There is no PATH search, shell command or project-supplied fallback executable.
The bridge must establish any project import paths it needs explicitly and keep
bootstrap dispatch/error handling independent of SDK imports. Resolve installation
targets from project metadata, never this fallback's `sys.executable` or
`sys.prefix`. An unavailable host Python or missing bridge still requires setup
guidance. Ordinary actions retain the strict configured-interpreter requirement.

## Bridge process ownership

Each bridge request owns a fresh POSIX session or a Windows job established
before child execution. POSIX inventory is checked before adapter launch; a
missing host `ps` utility stops before project effects. POSIX teardown inventories only process IDs, group IDs
and state, verifies session/group membership before signalling, and retires child
subgroups as well as the bridge group. Missing inventory is an explicit teardown
failure, not successful cancellation. A timed-out read-only teardown inventory
gets at most two fresh attempts; each `ps` call is capped at five seconds and the
remaining retirement budget, because a host running several builds at once can
take seconds to list its processes. The launch probe likewise allows three
ten-second reads before it reports the inventory unavailable. The termination grace and additional five-second
forced-retirement window share fixed deadlines, so short test graces do not
promise that an inventory fits within the grace alone. No request is retried,
and signalling always requires a complete fresh inventory plus session/group
revalidation. Persistent timeouts and other inventory failures retain the
unverified teardown receipt and known-root fallback. Root reaping, pipe draining
and that fallback retain their separate bounds. Windows retains its existing job owner and
uses [job accounting](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_accounting_information)
to verify no active members remain. Private protocol files keep Windows stdout
and stderr separate; the envelope reader is drained before handles are released.

Cancellation, timeout and an early bridge exit all retire owned descendants and
bound pipe draining before the request returns. Project cleanup must finish
within ten seconds while retaining its environment lease; the SDK grants at
least fifteen seconds before forced termination. POSIX installer subgroups must
stay in the bridge session (`process_group=0`, never `setsid`); Windows children
must not break away from the job. An unavailable inventory or failed drain is
reported as unverified teardown. Native Windows acceptance and standalone
project-wrapper containment remain separate from the SDK's tested POSIX and
mocked Windows contracts. A project must also protect mutation ownership after an
abrupt supervisor death; a lock owned only by the dead PID is insufficient.

POSIX teardown failures include a bounded JSON receipt in the error: the exact
owned bridge PID/session ID, failure stage and exception class, root exit code,
and at most 32 last-verified owned PID/group pairs with a truncation flag. Raw
exception text, arguments and environment values are omitted. A failed root-group
fallback records its exception class while preserving the original cause.
Preserve that receipt for read-only ownership inspection; it is not a cleanup or
retry authorization. `ownership: incomplete` and `retry_safe: false` remain set
on failure, including an output-drain failure after the session was verified empty.
Last-verified members are historical observations. A missing bridge PID, a free
lock, or an old membership list cannot prove that all current descendants are gone
or that an external effect did not occur. Earlier generic errors without a session
receipt cannot acquire that proof retrospectively.

## Optional delivery from retained inputs

Declare `retained_delivery_plan` in `adapter_actions` to offer a new delivery from
a saved run. The API-1 request values are exactly:

```json
{"run_directory": "/absolute/saved-run-directory", "destinations": ["declared-destination"], "run_overrides": {"declared-recipient-field": "[\"saved-device-id\"]"}}
```

The callback `Project.retained_delivery_plan(run_directory, destinations,
run_overrides=None)` returns an ordinary `Plan` (serialized as `Plan.data()` by
the bridge). `ManagerAPI.prepare_retained_delivery(...)` and CLI
`retained-delivery` use the same optional action. Unsupported projects fail before
an adapter process is invoked.

The manager checks retained plan/result identity and registered project scope,
declared destination IDs and ordinary non-secret run-field values. It rejects
retired runs, an unrelated returned project, a reused original workspace, and
returned journey destination metadata that differs from the requested scope.
The project owns source/archive fingerprints, selected platform gate closure,
recipient identity, provisioning, expiry and rebuild diagnostics. It may accept
an independently verified platform even when another failed; current HEAD need
not match the retained snapshot. Return a fresh workspace and verification/export/
delivery phases, without executing signing or external effects during planning.
The original run and its failed or unknown outcomes remain unchanged.

This action is distinct from `retry-device`, which retries one uncertain install
using the same verified prerequisites. Never reinterpret an unknown upload or
device intent as permission for a new effect.

## Windows completion observations

Lost guest-tools job handles are reconciled against the same invocation's
durable completion receipt and live worker identity. A transient status-query
failure or an empty reply is an unknown observation; it resets the continuous
confirmed-absence interval rather than admitting a replay. Five seconds of
confirmed absence can end reconciliation. The original operation deadline and
owned cancellation still bound unknown observations, and success requires the
matching receipt with an actual integer exit code.

[Developer guide](development.md)
