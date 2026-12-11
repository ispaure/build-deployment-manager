# Guided UI

## Run tabs and project controls

Each run tab has its own project picker, **Project settings…**, **More** and
**?** for searchable Help. Hover over a project name to see the checkout path.
Use **+** to open another run for the same or a different project. Drag a tab
out to detach it and use **Dock to Main Window** to return it. The main window
keeps one tab attached. Busy tabs keep their selected project until work and
cleanup finish. Closing the app offers to cancel active work.

Under **More**, add, locate or remove a registration, open **Accounts…** or
**Test machines…** (both pages of Manager settings), or open
[storage review](workflows.md#manage-build-storage).
**Check connections and settings…** prepares a plan you can inspect before
running verification. **Project tooling…** appears for projects that support it.
**Manager settings…** holds what every project shares: text size and local test
worker limits, accounts and keys, test machines and physical test devices.
Projects pick accounts, machines and devices from these lists.

## Choose work

| Work type | What it prepares |
| --- | --- |
| **Run checks** | Tests or checks for the chosen platforms. Operation-specific suites are shown when the project offers them. |
| **Build only** | A declared Build operation that produces artifacts without tests or delivery. |
| **Prepare and deliver** | A project-defined workflow with selected destinations, their required checks and package steps. |
| **Project operation** | The project's named operations and backends, including Package where offered. Package can have its own gates. |

Start with a **Preset** or choose **Custom run**. A preset supplies the work
type. Select **Override work type** to change it for this draft. The Manager
remembers the last choices per checkout. Changes to the draft are **Overrides
for this run** until you explicitly save them in the preset menu.

| Preset action | Result |
| --- | --- |
| **Reset overrides** | Reload the selected preset. |
| **Save as new preset…** | Save a private copy, including changes to a project suggestion. |
| **Save changes to selected preset…** | Replace the selected private preset after confirmation. |
| **Delete preset** | Remove the private preset and keep the current draft. |

Loading a preset invalidates the previous plan review. Execution approval is
given when you review a plan or a saved action.

- **Source** selects **Current files**, **Latest commit**, or a **Specific commit, branch or tag**. Current files may include edits if the operation supports them. Latest commit selects HEAD and excludes working-tree edits. The project checks source policy during preparation.
- **Platforms** sets the platforms and execution locations. Projects with an integrated workflow can offer multiple platforms. Other operations use one target and backend. Resolve unavailable choices explicitly.
- **Delivery** groups destinations and shows fields for selected recipients. Deselecting a destination excludes its inputs from this run. Add any required platform shown for a selected destination.
- **Options** holds applicable per-run values such as a focused test pattern, build number override or release identifier. Persistent defaults belong in **Project settings…**.

The overview shows proposed work. Select a card to open its matching input.
Hover over a card, or focus it by keyboard, to trace prerequisites and downstream
work. Use **View** to change orientation or enable **Follow mouse**, and **Fit**
or zoom to inspect a dense map. Requirement buttons open the relevant input.
**Next: review plan** resolves the exact commands and dependencies.

## Review plan

Check the source, execution hosts, settings, artifacts, destinations and the
authorization summary. **Build & Package** shows newly prepared outputs and
declared retained inputs. Selecting a card updates the persistent side pane.
Use its step selector for details while the workflow overview stays open.

Preparation runs in the background. Use **Cancel preparation** and wait for it
to stop if you need to interrupt it. Changing choices invalidates the in-flight
review. Resolve any preparation error before starting. When ready, choose
**Run reviewed plan** or **Start reviewed workflow**, as offered. Check what that
button authorizes in [execution and review](workflows.md#execution-and-review).

## Progress and results

| View | What to check |
| --- | --- |
| **Summary** | Final outcome, blocked prerequisites and the next action. For a failure, start here. |
| **Workflow cards and step pane** | Live or saved state, dependencies, waiting reasons, step durations and scoped evidence. Select a card, then a step. |
| **Tests** | Declared cases, outcomes and reported timings. Search or filter by outcome and, when the report includes stage metadata, by Smoke, Regression, Extended or Unspecified. Filters change the visible results only. |
| **Logs** | Output captured for the selected step. A saved log can be missing after storage cleanup. |
| **Artifacts / Deliveries** | Packages, recipients, action outcomes and available receipts, when present. |
| **Technical evidence** | Saved step record, run report, or the separate storage maintenance result, when available. |

The progress count includes finished failed or skipped steps. Step durations can
overlap. Active run time accumulates across attempts and excludes time between
attempts waiting for approval. Test case times come from project reports.

**Cancel active work** requests cooperative cleanup. Wait for the recorded result
before deciding [what to retry](workflows.md). If a test passed after an opted-in
infrastructure repair, its step inspector shows the attempts and where to find
the original failure and recovery evidence.

## Project History

Open **Project History**, select a saved run and choose **View selected run**.
The saved result opens in its own tab. Use **Back to current run** to return to
the draft or current result. Use **Open saved result file…** if the evidence is
outside the listed result folders. Reading evidence does not resume a run.
Continuation, retained-input delivery and device retries each have their own
review action when the project and saved evidence support them.

## Project settings

**Project settings…** applies to the selected checkout. Use **Run defaults** for
defaults, **Environments & tools** for runtimes and hosts, **Builds & signing**
for version and signing inputs, **Delivery** for providers, and **Advanced** for
other project fields. Search matches section names as well as fields. **Show
value sources** identifies where an effective value comes from. Where offered,
resetting an override previews the inherited value and applies it on **Save**.
Tracked values and protected identities can be read-only or have a dedicated
edit action. Use field **Help** or [delivery setup](delivery-setup.md) for
provider IDs and credential references.

[User guide](user.md)
