# Validate a Manager change

Run from the Manager Git checkout after [locked setup](../user/setup.md).
Use the real pinned commonUtils submodule. POSIX bridge tests need working
system process inventory through `ps`. The complete suite needs the locked
Qt dependencies.

## Lint the change

```sh
uvx ruff@0.14.0 check src tests
```

The pinned rules in `pyproject.toml` cover correctness, such as unused
imports and late-binding loop closures, not formatting. Lint is a quick
first pass; it never replaces the contracts below.

## Run the relevant contracts

```sh
.venv/bin/python -m build_manager.contracts
```

On Windows use `.venv\Scripts\python.exe`. The runner discovers `test*.py`
under `tests/` and starts each module in a separate interpreter.
Name modules to run only those, with or without `.py`; an unknown name is an
error. `--jobs N` runs up to N module interpreters at once and prints each
module's output as one block when it finishes. A final line reports the
elapsed time and every failed module.

```sh
.venv/bin/python -m build_manager.contracts test_cli test_executor
.venv/bin/python -m build_manager.contracts --jobs 8
```

On a computer that also runs builds, start the full suite in a `test` slot so it
waits its turn while the host is busy:

```sh
.venv/bin/build-manager slot --class test -- .venv/bin/python -m build_manager.contracts
```

Fixtures never queue in the host's line. The runner removes the slot's
variables from its test interpreters and points `BUILD_MANAGER_RESOURCES` at
an admission folder of its own, removed afterwards, where no class waits for
the host to quiet down. So fixtures don't hold this host's slots, don't show
in `build-manager queue`, and their timing doesn't depend on the host's load.
A `BUILD_MANAGER_RESOURCES` the caller sets is kept.

The runner
puts the checkout's `src/` and `vendor/` on the child import path and propagates failed
or abnormal child exits. GUI fixtures use offscreen Qt by default. Explicit
Qt platform choices are supported. Windows offscreen runs use system fonts
when a font directory is available and no override was supplied.

To run a single test module directly, use unittest discovery with its exact filename.

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -p test_documentation_ui.py -v
```

Set `QT_QPA_PLATFORM` through the shell's environment syntax on Windows.
The Help test opens the shipped wiki through the real commonUtils reader and
checks navigation to both guides. For documentation edits, also verify all
pages begin with an H1, the landing pages link every child, and local file
links, heading links and examples resolve.

| Change | Start with these modules in `tests/` |
| --- | --- |
| Registry, interpreter or settings | `test_registry.py`, `test_bridge_process.py`, `test_configuration_files.py`, `test_project_settings_ui.py`, `test_project_tooling.py` |
| Preparation, review or workspace UI | `test_preparation_lifecycle_ui.py`, `test_review_workspace_ui.py`, `test_guided_ui.py`, `test_history_navigation_ui.py`, `test_grouped_workflow.py` |
| Execution, cancellation or recovery | `test_executor.py`, `test_scheduler.py`, `test_workflows.py`, `test_saved_run_cancellation.py`, `test_infrastructure_recovery.py` |
| Suites, progress or evidence | `test_example_project.py`, `test_test_route.py`, `test_test_manifest.py`, `test_test_results.py`, `test_test_progress.py`, `test_event_stream.py` |
| CLI, reviewed delivery or provider actions | `test_cli.py`, `test_journeys.py`, `test_start_uploads.py`, `test_retained_delivery.py`, `test_device_retry.py`, `test_provider_transports.py`, `test_delivery_steps.py`, `test_pending_installs.py` |
| Storage, holds or older results | `test_storage_inventory.py`, `test_storage_cleanup.py`, `test_command_storage.py`, `test_storage_ui.py`, `test_history_roots.py` |
| Host, guest or device transport | `test_hosts.py`, `test_guest_workload.py`, `test_parallels.py`, `test_windows_guest.py`, `test_android_emulators.py`, `test_apple_simulators.py`, `test_simulator_ledger.py`, `test_simulator_pool.py` |

Choose tests for the actual changed behavior. For lifecycle changes, cover
cancellation and any late completion after a selection changes or a window
closes. For external effects, exercise interrupted and unknown outcomes,
evidence verification and scoped continuation. For storage, exercise live
holds, changed identities, old result roots and a partial or cancelled cleanup.

## What each pass establishes

| Evidence | Scope |
| --- | --- |
| Portable contracts and offscreen Qt | Wire protocol, child ownership or simulated transport, review and recorded-state invariants, or layout with the tested Qt configuration. |
| Consumer compatibility | The tested adapter and suites with the explicitly selected project interpreter, Manager dependency and commonUtils. Follow [cross-consumer acceptance](adapters.md#explicit-cross-consumer-acceptance) and [Logistics integration](logistics-integration.md). |
| Native host or guest acceptance | The actual OS, architecture, runtime/tools and selected backend. Record native window or accessibility checks separately from offscreen checks. |
| Device, signing, hosted and provider acceptance | The exact execution host, project gates, package, recipient and operation that ran. Use only authorized targets and accounts. |

Report the source and dependency identities, interpreter, host/architecture,
tested scope, skips or failures and the evidence location. Save new raw Manager
evidence under ignored `tmp/evidence/<run-id>/`. Resolve historical
receipts at the recorded paths. A skipped required platform check cannot
satisfy a project's release gate.

## Historical acceptance

These are source-bound checkpoints. Later Manager or consumer changes require
their own validation. Receipt paths are relative to the checkout that ran
each record, which may be a guest or the consumer project, not this checkout.

| Scope | Recorded result |
| --- | --- |
| Logistics desktop backend, October 25 | Dedicated Fedora 44 ARM64 and Windows 11 ARM64 guests passed the scoped project checks. Windows used x64 CPython under emulation. The corrected application cases ran at Logistics `14e9c13c` with commonUtils `b105857d`. Raw attempts are recorded at `test-results/logistics-native/`. |
| Manager guest and onboarding, October 31 | Fedora completed the 98-module run. Windows' full run found a CLI Unicode issue and 77 focused cases passed after the fix. The full Windows run was not repeated for that revision. Recorded evidence is at `test-results/adapter-generalization/`. |
| Fedora inspector layout, November 4 | The owned Fedora ARM64 guest passed 42 focused offscreen layout cases on a candidate based on SDK `ffbc831` and commonUtils `64f9330`. |
| Logistics SDK compatibility and Fedora contracts, November 4 | Logistics `f3166c7`, SDK `8ad92eb` and commonUtils `66b9eed` passed 198 consumer cases. A separate Fedora run at Logistics `c5bd805` with those SDK and commonUtils revisions passed all 115 SDK modules. |
| Windows offscreen and fixture cleanup, November 4 | A dedicated ARM64 Windows guest using x64 CPython passed 40 focused cases at SDK `5d068f4` with commonUtils `888872d`. Later hosted and matched-runtime diagnostics observed private interpreter cleanup failures. The bounded cleanup helper received focused qualification. A complete hosted Windows SDK pass was not established in that record. |

The former validation ledger and design audits are available in Git at the
pre-rewrite revision. To recover the original notes or receipt paths, use
`git show 5fb2b4a41322e2d464313fbc3760f0f56e9589ee:docs/development/validation.md`.
The same revision contains the earlier UI briefs and developer audit.

[Developer guide](development.md)
