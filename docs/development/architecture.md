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
The [module map](module-map.md) lists every module and which ones are Qt;
all others are headless.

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
| `manager_style.py`, `ui_components.py` | Application look and action hierarchy. |

`manager_style.py` installs the application stylesheet from `app.main`. It
follows the Logistics/commonUtils surface conventions: regions are separated
by surface colour and single hairlines, tabs are underlined, and item views
select rows with the palette's `Accent` role, a soft blend of the highlight
into the base colour, with normal text colour. Every colour is a palette role,
so light, dark and accent changes repaint without a new stylesheet. Custom
delegates check `soft_selection_active()` before painting highlighted text.
`tuned_roles` corrects the platform roles that read poorly on these surfaces
and is recomputed on every light/dark switch: `PlaceholderText` (secondary
text, headers and captions) becomes an opaque grey with at least 4.5:1
contrast on both base and window, and in dark mode the macOS dimmed selection
colour (brown for an orange accent) becomes a clearer tone in the system
accent's hue under opaque highlighted text, and too-faint dark hairlines
(`Mid`) and hover (`Midlight`) are lifted. Roles the manager set are dropped
before the next scheme is read, so they never keep the previous scheme's tone.
Widgets with fixed per-theme colours, such as the Home outcome chip from
`status_colors`, restyle on `PaletteChange`.
Dynamic properties choose variants: `segmented` on a QTabBar for second-level
views, `stageBar` for the run steps, and `quiet` (or `setFlat(True)`) for
secondary commands. `style_button(button, role)` keeps one `primary` action per
stage, `secondary` for bordered alternatives and `quiet` for commands beside
content. Set dynamic properties before a widget is first shown.

Errors that are not test results open `ErrorDialog` through
`ui_components.show_error`: the summary, the full redacted traceback and **Copy
details**. Examples are plan preparation, a run or retry that cannot start, an
unreadable saved run, an unverified result, unreadable settings and failed
storage or tooling requests. `ManagerPanel.report_error` also keeps the
one-line summary in the footer status. The dialog opens window-modal without
blocking (`open()`), and a newer failure replaces the older popup. Background
workers return `preparation_ui.failure_text(error)`, a string that carries the
traceback as `details`. Validation of user input stays inline beside the field,
and test failures stay in Progress & results.
`GripStyle` (a Fusion proxy in `manager_style.py`) draws dotted grips on
splitter and dock handles, and thin chevrons for arrow indicators.
Stylesheet-styled combo boxes, spin boxes and menu buttons use generated
chevron SVGs (`chevron_rules`), which are regenerated in the palette's colours
when the colour scheme changes. On Choose work, each page of `config_tabs` is
its own scroll area, so the page switch stays visible. `editor_scroll` names
the page on screen. `RunFieldsView.refresh_summaries` folds destination fields
that still hold their saved value (project default or preset baseline) into a
**Saved settings** line. `reveal(name)` expands it for requirement links.

The CLI never constructs these dialogs: it stays Qt-free, prints one JSON record
per line on stdout and logs failures to stderr through the commonUtils
`DebugLogger`, using `cli.StderrSink` and no presenter.

Progress & results leads with an outcome badge (`RunSummaryView.badge`) and
folds the captured source, hosts and destinations into the collapsed **Run
details** disclosure. Its evidence selector is an `EvidenceNavigator` with
`segmented=True`: checkable segment buttons drive the hidden combo box, which
remains the model, so pages still never acquire nested tab bars. Rare run
actions (`retained_delivery`, and `open_results` when it is not the next step)
sit in the footer's **More** menu; their buttons stay in a hidden holder and
keep their own enabled and hidden state.

In run mode, `ReviewPlanView._install_results_navigator` puts the task tree and
the workflow map in one `results_views` stack, toggled by **List** (the default)
and **Map**, beside the inspector. The list scales to large workflows and keeps
long names readable, as CI build pages do. The map stays available for
dependency questions. `select_next_failure` cycles through problem rows. The
selection heading prefixes a step with its card label, so platform copies of
the same step are distinguishable, and replaces the old `Scope: …` caption.
`scope_label` is kept hidden for its accessible text. The failing case's
traceback reaches `RunOutcomeView.traceback` through `present(traceback=…)`.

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
