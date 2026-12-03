# Trace a Logistics workflow

For operator tasks, see [Test, build and deliver Logistics](../user/logistics.md).
Use this page to locate the code that owns a Logistics run and to validate a
Manager change against the consumer.

## Identify the checkout

In the Manager environment, select the name or registration ID for the exact
worktree. These commands read the registration, declared capabilities and
saved evidence.

```sh
build-manager list
build-manager inspect REGISTRATION_ID
build-manager capabilities --project REGISTRATION_ID
build-manager presets --project REGISTRATION_ID
build-manager history --project REGISTRATION_ID --limit 5
```

`inputs` and `check-project` can call trusted project code. `plan` and
`check-project --prepare` can create snapshots and run project housekeeping.
Use [the CLI guide](../user/cli.md) for the distinction between discovery,
preparation, execution and continuation.

## Follow the owning code

Logistics files below are relative to the selected Logistics checkout.
Manager modules live under `Python/build_manager/` in this checkout.

| Question | Logistics owner | Manager owner |
| --- | --- | --- |
| Which operations, suites, hosts and destinations can be selected? | `build-project.json` | `registry.py`, `journeys.py`, `run_fields.py` |
| What becomes an executable plan? | `logistics_build/` bridge and planners (`manager_bridge.py`, `build_project.py`, `manager_journeys.py`) | `bridge.py`, `preparation.py`, `models.py` |
| Which source, settings and release gates apply? | `logistics_build/` source and test planners (`build_snapshots.py`, `manager_suites.py`, `validation_plans.py`) and `mobile_build/deployment/manager_settings.py` | Plan validation, `test_manifest.py`, scheduling and artifact verification |
| Which packages and recipients are allowed? | `logistics_build/` package and device planners, `mobile_build/deployment/` | Review, retained evidence, continuation and device retry |
| Which outputs can be kept, enrolled or removed? | `logistics_build/build_retention.py` | `storage_inventory.py`, `storage_cleanup.py`, `retention.py` |

Treat the reviewed plan as the record of exact commands and prerequisites.
Logistics' desktop and mobile host validation can include the pinned
commonUtils manifest before its project checks. Its native runtime and
release suites are additional gates where declared. Focused operations retain
their narrower scope. For delivery, inspect the exact package and destination
dependencies, including shared builds and explicit approval. See
[test manifests](test-manifests.md) and [journeys](journey-contract.md).

## Distinguish the three dependency identities

1. Read `build-manager-dependency.json` in Logistics for its declared Manager dependency.
2. Use the selected Logistics interpreter to inspect `build_manager.__file__` for the imported source.
3. Read the run report's `engine` for the Manager and commonUtils identities captured during execution.

A workflow's selected app source is a separate project-owned choice.
For a disposable compatibility probe, supply explicit source paths and the
project's own interpreter. On macOS/Linux, a local editable test can use:

```sh
BUILD_MANAGER_DEPENDENCIES=project PYTHONPATH="/explicit/project/Python:/explicit/manager/Python" \
  /explicit/project/.venv/bin/python -c 'import build_manager, commonUtils; print(build_manager.__file__, commonUtils.__file__)'
```

Use the dependency pin recorded for the test, or explicitly identify the
candidate Manager source. Check both import orders when changing import
isolation. The bridge uses project dependency context automatically and clears
inherited Python path overrides. Standalone Manager execution uses its own
real pinned submodule.

## Validate a fix

1. Run the Manager contracts that own the changed behavior.
2. Use the Logistics interpreter, adapter fixtures and explicit dependency identities for the matching consumer contracts. Use disposable settings and source fixtures.
3. Record the Manager, Logistics and commonUtils revisions or working-tree identity with the result. Report separately any native host, mobile runtime, device or provider scope you actually exercised.

To investigate an existing run, read `build-manager status RUN` for failing
cases and recorded action outcomes. Then use `build-manager logs RUN --step STEP`
for the narrow evidence you need. Use the original paths for retained artifacts
and receipts. See [cross-consumer acceptance](adapters.md#explicit-cross-consumer-acceptance)
and [validation](validation.md) for what each check establishes.

[Developer guide](development.md)
