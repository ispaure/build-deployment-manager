# Headless automation API

`build_manager.api` is the manager's in-process automation facade; the
[CLI](../user/cli.md) provides the subprocess interface with `cli_schema=1`.
Both delegate to existing adapters, Plan/Phase contracts, Executor and recovery
mechanisms. No Qt or project modules are imported into the manager process.
Standalone package startup binds its checkout-local `vendor/` folder so
editable console entry points find the pinned commonUtils from any working
directory. Adapter processes explicitly select `BUILD_MANAGER_DEPENDENCIES=project`
and supply their own source root before importing the manager, preserving the
project's commonUtils in either import order. A missing manager submodule fails
with setup guidance; there is no search for sibling checkouts or replacements.
The project bridge continues to run in its declared interpreter with structured
JSON stdin/stdout. `API_VERSION` is 1; Plan/result schema versions are separate.

## Python surface

```python
from pathlib import Path
from threading import Event
from build_manager.api import (
    ManagerAPI, plan_info, run_plan, summarize_run_report, read_status, read_logs, review_run,
)

api = ManagerAPI(registry=Path('/private/manager-config'))
capabilities = api.capabilities(project='REGISTRATION_ID')
plan = api.prepare_plan('Check', 'native', 'Local',
                        project='REGISTRATION_ID', revision='working-tree')
plan.save('/tmp/check-plan.json')
reviewed = plan_info(plan)  # inspect the returned plan before execution
cancelled = Event()
report = run_plan(plan, '/tmp/check-run', expected_identity=reviewed['identity'],
                  cancelled=cancelled)
result = summarize_run_report(report, '/tmp/check-run')
tail = read_logs('/tmp/check-run', 'check', tail_lines=40, max_bytes=16384)
```

The example names are project-defined placeholders. `ManagerAPI.registry` exposes
the existing Registry for registration/selection changes. Facade methods:

| Method | Result and behavior |
| --- | --- |
| `capabilities(project=None)` | Registration, descriptor, host target/operation/backend mapping and journey; descriptor reads only |
| `inputs(project=None)` | Declared fields, adapter defaults and dynamic input choices; invokes trusted project code |
| `tooling_status(project=None)` | Optional read-only bootstrap readiness before normal adapter imports |
| `update_tooling(project=None, *, confirmed=False)` | Explicit project-owned repair to its declared dependency; blocked active environments remain untouched |
| `prepare_plan(operation, target, backend, *, project=None, **values)` | Plan from the isolated adapter; validates declared choices |
| `prepare_journey(goal, platforms, destinations, *, project=None, **values)` | Validated combined Plan; optional `backends` maps platform to execution host |
| `retire_run(run_name, *, project=None, confirmed=False)` | Retire one retained run and release its holds after confirmation. `retire_workflow` remains available for existing callers. |
| `history(project=None, limit=20)` | Project-owned recent report paths and statuses; limit 1–100 |
| `set_app_version(value, project=None)` | Ask the trusted adapter to edit its tracked app version |
| `cancel_run(output, *, expected_identity, confirmed=False, expected_attempt=None)` | Request cooperative cancellation of a run; the outcome stays in its saved result |
| `storage_inventory(project=None)` | Adapter-declared generated outputs, including active and pinned holds |
| `delete_storage(selections, *, project=None, confirmed=False)` | Delete reviewed `{group: [direct output name, ...]}` selections; requires confirmation |
| `storage_maintenance(plan, *, output=None)` | Run the declared maintenance policy of a trusted registration, only for a plan made by its current adapter. Descriptor edits after trust are accepted, as for runs |

The module-level `read_storage_maintenance(output)` reads the separate storage
maintenance result saved for a run directory.

Planning values include `revision`, `pattern`, `suite`, `release_tag` and
`run_overrides`, as applicable to the adapter. The facade does not invent suites,
destinations, snapshots or release policy. Inputs remain subject to the adapter's
existing declaration and protected credential rules.

## Execution and evidence

`run_plan(plan_or_path, output, *, confirmed=False, resume=False,
approval_identities=None, expected_identity=None, cancelled=None, event=None,
reconcile=None, event_format='snapshot')`
returns the complete Executor report. It does not print. `output` becomes an
absolute path. Fresh runs require a new output directory; resume requires matching
retained plan/report identities and the existing engine identity/recovery checks.

`cancelled` is a `threading.Event`; the caller owns signal/event integration.
`event` receives dictionaries on executor threads and must be thread safe.
The default `event_format='snapshot'` preserves existing phase events.
Choose `event_format='compact'` to transport running test inventories as
versioned frames. Lifecycle events, terminal phase records and retained reports
keep their existing shape. Callback failures are caller errors.
Calls block until the executor finishes or reaches review. The CLI installs and
restores SIGINT/SIGTERM handlers around execution and review.

For compact events, feed each dictionary to
`build_manager.event_stream.ExpandEvents().apply(event)` using one decoder per
ordered stream. Pass its returned events to the existing observer and ignore
`None`. For CLI JSONL, pass the inner `event` dictionary. The bundled UI uses
the same decoder and reads the retained report at completion.

A `type="test_inventory"` frame with `progress_schema=1` identifies the phase
in `id` and its inventory generation in `stream`. `sequence` increases within
that generation. The first frame of a checkpoint sets `checkpoint=true` and
clears the generation's provisional inventory. Data frames carry up to 64
`[index, row]` entries for the named `field`, either `test_files` or
`live_tests`. A commit frame carries the inventory `sizes`, the phase metadata
in `phase`, and the inventory `fields` to attach to that event. Apply the batch
only at commit. Sizes truncate inventories when a runner rewrites a report.

Observers that attach late or miss a sequence wait for a checkpoint before
publishing another inventory update for that phase. Running phases send an
initial checkpoint and refresh it about once a minute after reporting starts,
including while a test is quiet. Terminal phase events remain usable even if
an observer missed the entire live stream. For a disconnected stdout reader,
the transport must still drain stdout and deliver subsequent complete lines
from the same execution. Use `status --full` or the retained `result.json`
to recover authoritative evidence after an interruption.

A run stores each step's artifacts in `<run>/artifacts/` as
`<step>-<index><suffix>`, for example `build-simulator-0.zip`, so two steps
can declare the same name. Each artifact row in `result.json` records its
declared `name`: its path under the prepared `artifacts` folder for command
projects, else its file name. `<run>/artifacts/index.json` lists every
artifact's `step`, `name`, stored `file`, `kind` and `sha256`. Its `by_name`
maps each declared name produced by a single step to its file. History shows
the declared names.

`run_plan(..., preset=NAME)`, the run module's `--preset NAME` and
`build-manager start --preset NAME` record the preset name in a new run's
`result.json` as `preset`; it is descriptive only and never changes execution.
Resumes keep the recorded value. Home's history filters by it, and a run still
recorded as running is followed by re-reading `result.json` when it changes,
without taking any run lock.

The Manager window starts runs through `python -m build_manager.run_relay --
-m build_manager …`. The relay starts the executor in a new process session
(detached on Windows) with stdout and stderr going to unlinked temporary files,
passes them on to the window, and exits with the executor's code. Closing the
window or quitting the Manager ends only the relay; the run continues as a CLI
run would and is cancelled only through its cancel file.

On resume, optional `reconcile(step_id, row)` supplies project-owned, read-only
outcome verification for an uncertain external phase. The executor invokes it
under the run's supervisor lock. Return an evidenced receipt with `status='passed'`
for an already completed effect, or `status='not-performed'` to mark it interrupted
and eligible for the existing retry/review rules. Other receipt statuses fail
closed. Without this callback, unknown effects remain unknown and are not replayed.
`build_manager.reconcilers.reconciler(plan)` is the Manager's own callback, used by
`resume --reconcile` and the History continuation. It settles only the Manager's
device installs (`python -m build_manager.device_install install ...`); any other
unknown step raises an error naming it. `device_install.reconcile` needs the
attempt record's `before` listing (the app's bundle folder before the install) to
return `passed`. It keeps the unknown attempt record as `*.attempt-OPERATION.json`.

New phase attempts retain an operation-ID-bound `*.launch.json` record.
`launching` is persisted before the process constructor; `started` follows its
successful return. A completed admission failure or POSIX creation/exec failure
with explicit `not_started` proof remains failed and has `retryable=True`.
Failures after launch, uncertain constructor errors and interrupted running intents
remain unknown for external effects. Windows constructor errors remain conservative
because an error may occur after its child starts. No duration, missing-log check,
or older unknown record is treated as proof that an effect did not happen.

For delivery, call `review_run(output, *, cancelled=None)` to verify prerequisites
and obtain pending external step identities. It returns `identity`, `plan`,
`status`, `approvals` and `prerequisites` with retained/original artifact hashes.
Then pass `approval_identities={step: digest}`, `confirmed=True` and `resume=True`
to `run_plan`. Approval applies only to pending explicit external phases. The API
compares the reviewed digest and the executor checks it again at the effect gate.
No review command executes a phase. Authorization must come from the caller's
operator, not from the mere availability of a digest.

`read_status(output, full=False)` reads an atomic persisted snapshot. Compact
results use `summarize_run_report(report, run_directory)` (also available as `summarize(report, output)`): status, counts, per-phase diagnostics,
failed test samples and report location. `full=True` returns `result.json` data.
`read_logs(output, step, tail_lines=40, max_bytes=16384)` validates the retained
plan/report pair and a declared step log; it rejects traversal and symlink logs,
reads at most 64 KiB and returns a bounded tail with `truncated` and `bytes_read`.
This is inspection of trusted local evidence, not a sandbox for hostile files.

Preflight and evidence errors raise the existing `OSError`, `ValueError`,
`RuntimeError` or `KeyError`; cancellation during verification may raise
`commonUtils.runtime.operations.OperationCancelled`. Execution failures normally
return a report whose status is failed/cancelled/unknown/awaiting_review. Consumers
must inspect status. Python callers own output serialization; the CLI adds
credential redaction and versioned JSON envelopes. It retains existing
registration/planning field names. CLI syntax errors return structured JSON.

The legacy `python -m build_manager PLAN --output RESULTS` event interface remains
available for existing GUI/process consumers, including its cancellation marker
and reviewed-step arguments. New automation should use `build-manager` or
`python -m build_manager.cli` for compact results and discovery.

Use the CLI, registry and workflow fixtures in [Validation](validation.md) to exercise the facade with isolated interpreters and harmless external-action fixtures.

## Saved choices

The registry accepts either an operation selection (`operation`, `platform`,
`backend`, optional `suite` and `run_options`) or an integrated selection
(`goal` of `validate` or `deliver`, `selected_platforms`,
`selected_destinations` and `platform_backends`). Both forms accept
`revision`, `release_tag`, `build_override` and string-valued `run_overrides`.
Keep authentication in protected references.

`ManagerAPI.presets(project)`, `save_preset(name, choices, project=..., replace=False)`
and `prepare_preset(name, project=..., exclude_destinations=...)` use the existing registry selection schema.
Excluding every selected destination prepares the preset as `goal: validate` and
drops saved inputs that apply only to destinations.
Preset preparation routes through the ordinary bridge operation/journey validators;
project code remains isolated. GUI registry values are reused, with no second
preset store. `start` is prepare plus ordinary supervised execution.

## Reviewed continuation

`review_run` returns an optional `engine_change` binding the retained/current
runtime identities. `run_plan(..., resume=True, engine_review=identity)` accepts
only that exact reviewed pair. The executor records a transition and retained
phase IDs in `engine_history` after locked recovery verifies prior artifacts.

Every project's runs and the GUI use the same Manager checkout, so edits there
while a run waits change its engine identity. A checkout's identity lists each
uncommitted path with its digest (`changes`, up to 500 paths). When only paths
that no run imports or executes differ (`identity.used_by_runs` false:
`docs/`, `tests/`, `tmp/`, `.github/`, `.claude/`, Markdown and reST),
the resume continues without review and records the transition with
`unused_changes` and no review identity. A different commit, API version or
edit to any other path still needs the reviewed pair. Identities without
`changes` compare strictly. Make Manager changes in a separate worktree and
fast-forward the shared checkout once the suite passes; a fast-forward is a new
commit, which waiting runs review.
Retained phase records remain unchanged. Recovery invalidates successful
nonexternal consumers and cleanup transitively over `dependencies` and
`waits_for` when a prerequisite will run again. An unscoped whole-workflow cleanup
refreshes whenever work is scheduled. This prevents a prior no-op cleanup from
admitting concurrent owners on resume. Completed/unknown external effects remain
retained; stale external cleanup blocks automatic continuation instead of being
replayed. Unknown outcomes and pending artifact approvals retain their existing
recovery requirements.

`run_plan(..., resume=True, confirmed=True, approve_steps=('ready-step',),
retry_failed=False)` verifies and binds only the named pending external actions.
It avoids a caller-maintained approval JSON document. Duplicate, nonpending,
unknown or overlapping named/identity scopes are rejected before execution;
retained prerequisite bytes and engine changes keep their existing guards.
Explicit `approval_identities` remains supported for clients retaining review
digests. The compact report's additive `continuation` object exposes completed,
pending, failed and unknown actions plus suggested command argument arrays.
Its additive `device_actions` list names each device install that ended with
nothing installed because the device was locked or away: `step`, `device`,
`udid`, `reason`, `action` and resume `next_actions` (see [the CLI](../user/cli.md#locked-or-sleeping-devices)).
These are guidance, not authorization. A successful independent delivery leaves
other failed required branches and the overall failed status unchanged.

`ManagerAPI.prepare_retained_delivery(run_directory, destinations, project=...,
run_overrides=...)` returns a fresh plan through an optional declared adapter
action. It neither starts that plan nor reinterprets an uncertain install as
authorization. See [the retained-input contract](adapters.md#optional-delivery-from-retained-inputs)
for the exact payload, ownership and validation boundaries. The manager does not
require current HEAD to equal the retained source; the project must verify its
retained snapshot and selected platform's prerequisite closure.

[Developer guide](development.md)
