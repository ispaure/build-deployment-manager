# Discovering project and dependency tests

For registration through actual case results, use
[the runnable project walkthrough](adding-project-tests.md). This reference covers
execution discovery; descriptor suite choices and JUnit results are separate.

Projects declare their test inventory in `build-tests.json` at the checkout root.
The headless `build_manager.test_manifest.resolve_test_group_suites(root, group)` API returns the
selected suites and their transitive prerequisites in dependency order. It reads
data and Git metadata; it does not import tests, search neighboring repositories,
install dependencies or execute suites. Either the project adapter calls it against
the same captured source used by its build plan, or the project opts into the
[Manager test route](#manager-test-route), which does that without adapter code.

## Minimal convention

A project with a single conventional test root can start with:

```json
{"schema": 1, "suites": [{"id": "project", "groups": ["validation"]}]}
```

Exactly one of `Python/tests` or `tests` must exist; otherwise declare `directory`.
New Python test files should use `test_*.py` with meaningful test case names.
Organize larger suites under unit, contracts, integration, ui, native and
acceptance directories as described in [test organization](test-organization.md).
Keep suite IDs stable even if directories move. A manifest declares suite roots;
the project runner owns file discovery, framework support and case inventories.
No new directory layout is imposed on established shared libraries.

## Dependencies and prerequisites

```json
{
  "schema": 1,
  "suites": [
    {"id": "shared", "owner": "Python/commonUtils", "directory": "tests",
     "interpreter": "desktop"},
    {"id": "project", "groups": ["validation"], "after": ["shared"]}
  ]
}
```

`owner` defaults to the selected project root. A different owner must be a tracked
Git submodule inside that checkout, initialized at the indexed gitlink commit.
Test paths must remain within their owning checkout, including after resolving
symlinks. Missing suites, unknown prerequisites, duplicate IDs, cycles, mismatched
pins and ambiguous conventional roots fail planning with an explanation. Shared
libraries need no new files or pin changes: the consuming project explicitly
chooses which dependency suites its policy requires. This does not recursively
opt every dependency into testing or guess tests from arbitrary directories.

`groups` selects suites for an adapter-owned operation; `after` pulls in required
prerequisites even when they have no group. Multiple consumers can run in parallel
after a shared prerequisite passes. A failure blocks success-dependent consumers.
`timeout` is positive seconds, default 900. `interpreter` is an adapter environment
name, default `project`; discovery never guesses a virtual environment.

## Connecting an adapter

Use `build_test_phases(root, group, interpreters, runner, environment=...)` to create generic
test phases with explicit success dependencies. `interpreters` maps manifest
names to the project's configured isolated executables. `runner` is an argument
tuple; a whole argument `{directory}` is replaced with the resolved test root.
No shell command is evaluated. For example an existing isolated project runner:

```python
from build_manager.test_manifest import build_test_phases
checks = build_test_phases(snapshot, 'validation', {'project': project_python,
    'desktop': desktop_python},
    ('Python/tests/run_regressions.py', '{directory}', '--isolate-modules'),
    environment=environment)
```

Adapters with another framework can consume `resolve_test_group_suites` directly and preserve each
row's `after` dependencies while constructing their commands. Attach JUnit evidence
using the project's runner and [reporting helpers](test-organization.md), so the
manager can show actual counts, timings and failures. Merely declaring a suite
must never count as running it. Native acceptance, source identity, required
release scope and delivery policy remain owned by the project.

## Test structure and smoke gates

Projects can opt into source classification validation by declaring
`test_structure` at the root of `build-tests.json`:

```json
"test_structure": {
  "command": ["-m", "project.test_structure", "--check"],
  "interpreter": "host"
}
```

The interpreter is an adapter-owned environment key. The checker must inspect
source before importing tests and exit nonzero with file/line diagnostics for
missing, invalid or contradictory classifications. The manager emits a
`test-structure` setup phase with effect `inspect` and makes every selected test
phase depend on it. The check only reads source, so it never inherits a delivery
plan's external effect.
A failed checker blocks tests; always-run cleanup remains runnable. The captured
checkout must contain the checker and its declared test roots.

A suite may additionally declare `smoke_args`, for example
`["--profile", "smoke", "--mode", "fast"]`, understood by its owning runner.
The manager creates `<suite>.smoke` phases, preserves prerequisite ordering within
the smoke group, then gates all broad suites on all selected smoke phases. This
lets application smoke checks run before a complete dependency regression suite.
Smoke checks may be repeated in a complete diagnostic run; a smoke receipt never
substitutes for complete release coverage.

The standard source contract used by Logistics and commonUtils is the enum
`TestStage.SMOKE`, `TestStage.REGRESSION`, `TestStage.EXTENDED`. Python modules
provide `TEST_STAGE`, with optional `@stage(...)` class/method overrides. Native
standalone drivers and Go/Swift/Java sources can express the same enum member in a
`TEST_STAGE = TestStage.MEMBER` source comment. A project's validator owns its
inventory and language adapters; the manager must not import project test code
or assume which tests deserve each stage.

Profiles are cumulative: smoke, daily (smoke + regression), full (all stages).
Runners must distinguish selected, excluded and not-run coverage. Fast mode may
stop after a failed smoke gate, explicit fail-fast may stop at the first failure,
and diagnostic runs continue independent cases. Stateful native journeys may
stop when their retained state becomes invalid. Cleanup always runs. JUnit may
encode not-run entries as skipped with an explicit reason, while the owning JSON
report retains not-run status and incomplete coverage. Unrun or narrowed evidence
cannot satisfy a full release gate. Missing required dependencies and malformed
classification are preflight failures, not passing skips.

## Manager test route

A project can let the Manager run its `build-tests.json` suites without adapter
glue. Declare `test_route` in `build-project.json`; projects without it behave
exactly as before, and adapters that build their own Test plans keep working.

```json
"test_route": {
  "group": "host",
  "runner": ["tests/run_tests.py", "{directory}"],
  "report_args": ["--suite", "{suite}", "--junit", "{junit}", "--json", "{json}"],
  "interpreters": {"project": "manager/python", "manager": "@manager"},
  "environment": {"TOGA_BACKEND": "toga_dummy"},
  "inventory": {"command": ["manager/test_structure.py", "--inventory"],
                "interpreter": "project", "paths": "checkout"},
  "source": ["build-tests.json", "test-structure.json", "manager", "tests"],
  "platforms": ["host"],
  "operation": "Test",
  "before": ["Build"],
  "journeys": true,
  "max_workers": 2
}
```

| Field | Meaning |
| --- | --- |
| `group` | The `build-tests.json` group run by the Test operation and by gates. |
| `runner` | Runner arguments after the interpreter, with exactly one `{directory}`. |
| `report_args` | Appended to every smoke and suite phase. Exactly one `{junit}`; optional `{json}` and `{suite}` (the suite ID, also for its `.smoke` phase). |
| `interpreters` | Every interpreter name the selected suites and checker use. A value is a checkout-relative path, `{project}/<path>` or `@manager`, optionally per host (`{"darwin": ...}`). PATH is never searched. |
| `environment` | Optional variables for every route phase. |
| `inventory` | Optional checker command that prints `{"schema": 1, "files": [{"path": ...}]}` with checkout-relative paths. `paths` chooses suite-relative (default) or checkout-relative `test_files`. |
| `source` | Files and folders to capture. Required for adapter projects; command projects default to `commands.source`. |
| `platforms` | Declared platforms that offer the route operation. Default `["host"]`. |
| `operation` | The operation the Manager serves. Default `Test`. Adapter projects declare it in their capabilities; command projects must not also declare it as a command operation, and it is added to their derived capabilities. |
| `before` | Build operations that get the route's phases as gates. |
| `journeys` | Adapter projects with a journey capability: also gate journey plans. Default `false`. |
| `max_workers` | Workers for the route's own Test plans, 1–16. Default 1. Gates keep the build plan's setting. |
| `skipped_tests` | `allow` (default) or `fail`. With `fail`, a skipped JUnit case fails its suite step, so a delivery gate cannot pass with checks unrun, for example when a tool such as Node is missing. Either way, step cards and the run summary count skipped cases and list their reasons. |
| `include_ignored` | `true` copies files Git ignores inside the route's source; by default a capture skips them. |
| `expected_skips` | With `skipped_tests: fail`, regular expressions for skip messages that are expected under the Manager, such as tests that need a Git checkout (captures never are one) or a private game copy. A skipped case whose message matches one does not fail the step; any other skip still does. A case without a message is matched by `classname.name`. |

`@manager` is the Manager's own interpreter. Phases on it get the running
Manager's `Python/` source root as `PYTHONPATH`, so contract suites test the
Manager that runs them. A frozen Manager has no interpreter to offer, and
planning such a suite fails with an explanation. Other route phases run with
`PYTHONPATH` and `PYTHONHOME` cleared. `{source}`, `{project}` and
`{manager_checkout}` expand in runner arguments, report arguments and
environment values. An inventory command on `@manager` gets the same source root. Registration validates the block's shape, the platforms and
the named operations; planning reports missing interpreters, groups and suites.

### Test operation

For the route operation on a declared platform with the `Local` backend, the
Manager prepares the plan itself; no adapter request is made. It copies the
declared source into a fresh `prepared-<id>` folder under the registered results
directory, skipping `__pycache__`, `.git`, `.venv`, `test-results` and `.DS_Store`
entries that local runs leave inside it. Other ignored files inside listed folders
are copied, so list test inputs rather than folders holding build outputs. Links
and paths outside the checkout are refused, as for command projects. It then calls `build_test_phases` on that snapshot: `test-structure`,
then `<suite>.smoke`, then the suites. Each smoke and suite phase gets fresh
`<phase>.xml` and `<phase>.json` paths, declared in `artifacts` with types `junit`
and `json`. When an inventory command is declared, it runs once in the snapshot
with its declared interpreter, and each phase lists the files under its suite
directory as `test_files`. Phase labels come from matching `test_suites` labels.

Selecting one suite passes `values.suite`. The descriptor's `test_suites` must list
it for the route operation and platform, and the suite must list its own ID in its
`groups`; its `after` prerequisites are included. Focused patterns, other
revisions, release tags and build overrides are refused. Run overrides and
workflow options are ignored, because no adapter reads them.

### Gates on builds and journeys

For every operation in `before`, the Manager asks the adapter or command project
for its plan as usual, then puts the route group's phases ahead of it. Every root
step (no dependencies, not an `always` cleanup) depends on all gate phases, so a
failed label check, smoke phase or suite blocks the build while cleanup still runs.
A command project's gates test the same snapshot its build captured. An adapter's
build keeps its own source identity; the Manager captures the route source
separately under `test-route-<id>/` inside the plan workspace and records its
digest in the plan's `adapter.test_gates`. With `journeys: true`, journey plans
are gated the same way, each platform's validation steps start with the gate
suites so journey outcomes include them, and the plan is validated again with
`journeys.validate_plan`. Gate
phase IDs must not repeat adapter step IDs; remove an adapter's own gates first.
If the gates cannot be prepared, a command project's fresh workspace is removed;
an adapter's workspace is left to the adapter.

### Adapter request fields

`plan`, `journey_plan`, `verification` and `retained_delivery_plan` requests
include `manager_python`: the Manager's interpreter, or `null` for a frozen
Manager. Adapters that run Manager helpers use it instead of guessing
`<manager_checkout>/.venv/bin/python`.

[Developer guide](development.md)
