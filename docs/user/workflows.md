# Workflows, review and recovery

## Execution and review

Before starting, check the selected source, hosts, ordered prerequisites,
prepared outputs and authorization summary in **Review plan**. Preparing a
plan can capture project source. It does not start the plan's commands.

A fresh GUI **Start reviewed workflow** authorizes selected Firebase and
TestFlight uploads and GitHub actions, including hosted tests. Each waits for
its required checks and verified outputs. GitHub-hosted checks can run without
selecting a release. Other actions, including development-device installs, can
pause after preparation for separate review. Saved runs retain their original
approval rules. CLI runs default to the CLI's [separate review flow](cli.md#review-and-continue-delivery).

## Recover or continue

Start with **Summary** and keep the original results directory. Follow a blocked
step to the prerequisite that failed.

| Recorded state | What to do |
| --- | --- |
| **Awaiting review** | Choose **Review and continue delivery…** or **Review and start GitHub checks…**, as offered. Verify the exact package, source and recipient, then approve only the intended pending actions. Declining leaves the run available. |
| **Waiting to reconnect** | Reconnect the selected device or cancel. Where declared, the pre-install check retries availability and releases its worker between attempts. Other eligible branches can continue. |
| **Failed check** | Use **View failing test** or the **Logs** evidence view. Use **Retry unfinished steps…** if the retained source and settings still apply. Prepare a new plan if the fix changes the source or choices. |
| **Cancelled or interrupted** | Inspect the saved steps and receipts after cleanup. Some work may have completed, and an interrupted external action may be uncertain. |
| **Unknown outcome** | Check the provider or device for a receipt or actual result. Use **Continue independent steps…** if other work is eligible. The uncertain action and its consumers stay frozen until reconciled. |
| **Missing or changed artifact** | Restore the exact verified artifact if possible. Otherwise prepare a new run. |

**Continue ready delivery…** appears when the saved run has independently ready
delivery. Leave **Retry failed checks and their blocked steps** unchecked to
continue only the selected ready branches. The overall run can remain failed
even when a selected delivery succeeds. Check that action's receipt.

If the project supports **Retry device install…**, review a separate attempt for
the same app and recipient after checking the original outcome. For supported
Android retries, enter the current Wireless debugging IP and port, or leave the
field blank to reuse the existing connection. The original record stays in
history. For new recipients, use **More → Prepare delivery from saved run…** where
offered. It prepares a new plan from eligible retained inputs. Review the
captured source and the new recipients before starting.

A test phase that opts into infrastructure recovery may get one recovery
attempt per target per run. The Manager checks that the environment failed and
that the original worker stopped before allowing repair and a repeat. Read the
original test, diagnosis and retry evidence in the step inspector. A timeout
alone or a known test failure is insufficient. Personal devices and held
machines are outside recovery scope.

Active runs use leases. Pending review or reconciliation can keep declared
files on a seven-day hold. Passing prerequisite work is reusable while its
identities still match. A resume after an engine or dependency change requires
[separate engine review](cli.md#review-and-continue-delivery).

## Diagnose and share a failure

1. In **Summary**, open **View failing test** or **View blocking step**, or switch to **Logs**. Use the failing test or step and its outcome first, then the relevant log tail.
2. Select **Copy diagnostics…** beside the problem. Review the preview and turn off **Include log or traceback excerpt** if the excerpt is unnecessary.
3. Select **Copy** and share the text manually. Review it for sensitive information before sharing.

**Manager settings → Manager diagnostics…** lists reports from earlier Manager
sessions. A session that stopped with an error also shows a notice above the run
tabs; one that was force-quit or cut off by a restart is only listed. These
reports describe the Manager application. Check **Project History** for the
workload outcome, and dismiss reports you no longer need. A preparation failure keeps your choices and may offer diagnostics
before any run exists.

## Manage build storage

Open **More → Manage build storage…** for the selected checkout. Use
**Clean up caches…** to review eligible project-declared rebuildable caches.
The next build may take longer while caches rebuild. The storage window stays
open beside the Manager, so you can keep working while a review or cleanup
runs. You confirm each cleanup once; its result appears at the bottom of the
storage window.

| In **Show storage details** | Action |
| --- | --- |
| **Builds and files** | Select entries and choose **Review cleanup…**. Removing snapshots, workspaces or packages can prevent retry or reuse. |
| **Saved runs and test results** | **Remove bulky files…** clears logs, screenshots, recordings and copied files while keeping structured run records, reports and receipts. It removes an unstructured evidence folder whole. **Delete entire runs…** also deletes those history records. |
| **Advanced** | **Retire selected workflows…** releases those runs' holds and disables continuation while keeping the original evidence. Where offered, adoption enrolls an explicitly disposable location into project cleanup policy. |

Inside a checkout, runs are in `tmp/build-manager/runs/`, one folder per run
named by UTC time, operation and a short ID. `tmp/build-manager/README.md`
explains the other `tmp/` folders: `tmp/build/` for build trees and caches,
`tmp/evidence/` for checks run outside the Manager and `tmp/scratch/` for
throwaway files. Runs in older folders such as `tmp/test-results/` stay in
History and in this review, including runs saved one topic folder down, such as
`tmp/test-results/<topic>/<run>`.

Read the preview for paths, effects and exclusions before confirming. The
Manager rechecks protection and identity after confirmation. Active leases,
workflow holds, pinned files and unresolved outcomes can protect entries.
Retiring a run leaves other runs' holds and explicit pins in place.

**Size on disk** estimates allocated bytes. Check freshness and completeness,
and use **Item details…** or the optional **Show space chart** for more context.
**Available to review** estimates eligible files before live preflight. Actual
freed space depends on the filesystem.

Use **Stop** to cancel a scan or to stop cleanup between entries. If a deletion
is already in progress, **Close** waits for that entry to finish. Check the
completed, skipped and failed entries after refresh. An incomplete deletion can
leave a partially removed tree.

[User guide](user.md)
