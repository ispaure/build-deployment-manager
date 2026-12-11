# Manager architecture

| Owner | Responsibility |
| --- | --- |
| Manager | Registration, settings mechanics, plan validation, scheduling, process and transport supervision, review, history and retention mechanisms. |
| Project | Descriptor and adapter, interpreter, source snapshots, suites, commands, release gates, package and recipient policy, and storage ownership. |
| commonUtils | Shared APIs for atomic writes, locking, bounded I/O, process helpers and reusable widgets. |

`Python/` is a source root. Use `import build_manager`. Standalone Manager
processes bind to the pinned real `Python/commonUtils` submodule. The bridge
explicitly sets `BUILD_MANAGER_DEPENDENCIES=project` for project processes
and clears inherited Python path overrides. The project controls its own
imports and pin. Keep headless modules free of Qt and project imports.

## Follow a run

1. `registry.py` resolves a trusted checkout and reads its `build-project.json` descriptor. A registration identifies one checkout, even when several share a project ID.
2. `preparation.py` sends choices through `bridge.py` to the project's isolated interpreter. The adapter may capture source and return executable plan data. A command descriptor can use the built-in `command_project.py` adapter.
3. `models.py` validates the plan's source, steps, dependency edges, artifacts and effect declarations. The GUI or CLI exposes the exact plan for review.
4. `executor.py` admits phases under the [scheduler's](scheduling.md) dependency, resource and approval rules. It writes intent before launching a process, supervises the owned workload and handles declared cleanup.
5. `run_recording.py` publishes the result. `workflows.py` and `history.py` use retained plan, outcome and evidence identities to read or continue work. An uncertain external effect remains unresolved until reconciled.

A **phase** is an executable step. A **backend** is its execution location,
separate from the target platform. A **gate** requires prerequisite evidence.
A **journey** combines platforms and destinations in one plan. A **receipt**
records an operation's outcome. A **preset** supplies choices to a fresh plan.
See the [adapter](adapters.md), [journey](journey-contract.md) and [automation](automation-api.md)
references for their wire and execution contracts.

## UI ownership

| Owner | Responsibility |
| --- | --- |
| `app.py`, `ui.py` | Project controls and run tabs, stage navigation, settings, and entry points for retained actions. |
| `configuration_ui.py`, `proposed_workflow.py` | Choice entry and the descriptor-driven proposed workflow. The exact steps come from preparation. |
| `preparation_ui.py`, `selection_persistence_ui.py` | Asynchronous preparation and serialized remembered writes. New selections invalidate old review generations. |
| `review_presentation.py`, `review_ui.py` | Redacted plan presentation, workflow map and selected-step inspector. |
| `run_session.py`, `run_state.py`, `run_ui.py` | Qt process ownership, event buffering and live or retained result presentation. |
| `history_ui.py`, `continuation_review_ui.py` | Saved-run navigation and explicit continuation with cancellable artifact checks. |

Review plan and Progress & results both use `ReviewPlanView` with
`nested_navigation=False`. Card selection updates the persistent side pane
while keeping the overview open. Preserve the dormant nested browser in
`grouped_workflow_ui.py`, its grouping and map code, and its tests for the
separate UX review.

The workflow map's geometry is pure and headless in `workflow_graph.py`:
columns, merged stage headings (`section_spans`) and connector routes
(`route_connections`). Adjacent columns of one stage share a single heading
and tinted band. A connector that skips columns runs along the nearest free
track between the cards it passes, never through a card, then fans out
before its targets. `workflow_cards_ui.py` only measures cards and paints
those routes, in either orientation.

Preparation and retained verification run outside the Qt thread. Keep Qt
updates on the GUI thread and bind worker results to the request generation.
A cancellation, selection change or close discards late success and failure.
Leave Start disabled until the review is ready. History opens independent
saved evidence. Live and retained views use the same phase state and preserve
scope during updates. Displayed dependencies and predicted states are
presentation data. Admission and outcome remain executor responsibilities.

## Shared and platform boundaries

- Shared primitives come from the pinned commonUtils library. Manager wraps them where it owns policy. For example, `locking.py` resolves the logical workspace lock to a stable sibling file so cleanup can retire the workspace without removing an open lock.
- Guest and device transports carry owned identities and durable results. See [guest execution](project-integration.md#shared-guest-execution) and [provider boundaries](providers.md).
- Leases protect active work, holds keep evidence available for pending work, and pins preserve explicitly kept output. See [storage management](storage-management.md).
- Run diagnostics preserve evidence and provide an explicit sharing preview. See [failure diagnostics](failure-diagnostics.md).

[Developer guide](development.md)
