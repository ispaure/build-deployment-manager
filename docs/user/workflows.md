# Workflows, review and recovery

## Apple TV and Apple Watch in the Devices hub

Add paired Apple TVs and Apple Watches under **Manager settings → Devices**. An app that declares an Apple TV destination lists it separately from iPhone and iPad in its delivery plan. Select the TV for that project before building: if its development profile doesn't cover that TV yet, the Manager registers the TV with your team and remakes the profile before the build. Keep the TV on and awake for that first build.

Apple Watch companion apps installed through a paired iPhone appear under the watch's own **Builds on this device** list. NOLF2 declares its Watch bundle separately and still builds it using the existing **Apple Watch companion** option for the iPhone package.

For the selected Apple device, the hub asks Xcode for installed apps and shows the version, build and reported source of the registered project apps. **Development** and **TestFlight** use explicit device evidence. **App Store / TestFlight** means Xcode reports a non-development install and does not identify the store channel. When the device is unavailable, the list shows the Manager's last verified install records.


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
| **Passed\*** or **Completed\*** | The build and its checks passed, but a delivery didn't finish. See [build passed, delivery incomplete](#build-passed-delivery-incomplete). |
| **Failed check** | Use **View failing test** or the **Logs** evidence view. Use **Retry unfinished steps…** if the retained source and settings still apply. Prepare a new plan if the fix changes the source or choices. |
| **Cancelled or interrupted** | Inspect the saved steps and receipts after cleanup. Some work may have completed, and an interrupted external action may be uncertain. |
| **Unknown outcome** | Check the provider or device for a receipt or actual result. Use **Continue independent steps…** if other work is eligible. The uncertain action and its consumers stay frozen until reconciled. |
| **Missing or changed artifact** | Restore the exact verified artifact if possible. Otherwise prepare a new run. |

**Continue ready delivery…** appears when the saved run has independently ready
delivery. Leave **Retry failed checks and their blocked steps** unchecked to
continue only the selected ready branches. The overall run can remain failed
even when a selected delivery succeeds. Check that action's receipt.

An iPhone or iPad that loses its Wi-Fi connection during an install is waited
for within the same step. The Manager checks whether the app arrived and copies
it again only if it did not, so a brief drop needs no retry. A device that stays
away, or an install that fails for another reason, still ends the step.

### Build passed, delivery incomplete

A run whose build and checks all passed, but that didn't reach every device or
service, reads **Passed\*** in its run summary and **Completed\*** in Home and
Run history. A short note says what was missed, such as `Not installed on
YAGI-IPAD (unreachable); install pending`. The destination reads **Partly
delivered** when some of its devices got the build. Home and Run history count
such a run as a success (**Last success**, the 30-day count and the
**Successful** filter), and Run history also lists it under **Needs attention**
until the delivery is finished. Install a pending build with
`build-manager install-pending --confirm`, or use **Retry unfinished steps…**
once the device or service is back.

Only deliveries count here: installs, uploads, publishing, and each device's
ready check before its install. A failed build, test or code check, or a failed
set-up of a delivery tool such as the Firebase CLI, still reads **Failed**. So
does a delivery whose outcome is unknown. The saved `status` stays `failed`, so
scripts and exit codes don't change; `build-manager status` adds
`build_passed`, `display_status: passed_partial` and `display_note`.

### Locked or sleeping iPhones and iPads

An iPhone or iPad that has been locked for a while can refuse installs over
Wi-Fi until someone unlocks it. Xcode reports "The device has not been unlocked
recently". Apple does not say how long "recently" lasts, and a locked device
often still accepts installs: a locked iPhone may take four in a row while a
locked iPad refuses. So the Manager never holds an install back because a
device is locked. It always tries the install first.

Only when the device refuses for that reason, or drops off the network, does
the step say which device needs attention, once per device per run:

- The step's output says, for example, **Unlock YAGI-IPAD to continue the
  install:** followed by the reason (locked too long, not unlocked since it
  restarted, or asleep, off Wi-Fi or turned off).
- In the Manager window, the run's status line shows what to do. There is no
  popup or sound, and a desktop notification only if you turned on **Manager
  settings › General › Notifications**.
- The step waits up to 10 minutes. It checks the device every 15 seconds and
  tries again as soon as the device reports unlocked, or about once a minute
  while it is reachable but still reports locked, since that report is only a
  hint. A device that is asleep or off Wi-Fi is not tried until it is back. A
  refusal doesn't use up one of the three copies allowed for dropped
  connections.

From the command line (`build-manager start`, `run` or `resume`), the step
doesn't wait unless asked. It ends at once, and the result's `device_actions`
names the device, the reason and the exact `resume` command to run once
someone has unlocked it (see [the CLI](cli.md#locked-or-sleeping-devices)).
Pass `--device-wait SECONDS` to wait as the window does.

If the device is still locked or away when the wait ends, the step fails and
says which problem it was and that nothing was installed. It doesn't end as an
unknown outcome, so there is nothing to reconcile. Unlock or wake the device,
then use **Retry device install…** or **Retry unfinished steps…**, or run
`build-manager install-pending --confirm`. When those installs are all the run
missed, its result says `outcome: install_pending` and Home shows
**Completed\* · install pending**: see [waits and pending installs](device-waits.md)
and [build passed, delivery incomplete](#build-passed-delivery-incomplete). An install
whose outcome was already unclear, such as a dropped copy that the device
could not confirm, still ends as **Unknown outcome**.

To check this by hand, lock an iPad that is connected over Wi-Fi and wait until
it refuses installs. That can take several minutes; leaving it locked
overnight is a sure way. Start a delivery to it from the Manager window and
wait for **Unlock … to continue the install** in the status line, then unlock
the iPad. The install should go ahead within about 15 seconds. To check the
timeout, leave the iPad locked. After 10 minutes the step should fail with
"stayed locked … Nothing was installed", and **Retry device install…** should
offer the step. A locked iPhone that still accepts installs should install
with no message at all.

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
sessions. The Manager shows a notice for recorded errors and keeps interrupted
sessions with no error details in the list. These reports describe the Manager
application. Check **Project History** for the workload outcome. The Manager
has 32 diagnostic slots and reuses the oldest interrupted-session marker without
error details when it needs room. You can dismiss reports you no longer need.
A preparation failure keeps your choices and may offer diagnostics before any
run exists.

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
| **Saved runs and test results** | **Remove bulky files…** clears logs, screenshots, recordings and copied installers (`.ipa`, `.apk`, `.aab` and zipped apps) while keeping structured run records, reports and receipts. It removes an unstructured evidence folder whole, and so a folder that something other than a run wrote into `tmp/build-manager/runs/`, unless the project's adapter lists that folder as its own storage. **Delete entire runs…** also deletes those history records. |
| **Advanced** | **Retire selected workflows…** releases those runs' holds and disables continuation while keeping the original evidence. Where offered, adoption enrolls an explicitly disposable location into project cleanup policy. |

Inside a checkout, runs are in `tmp/build-manager/runs/`, one folder per run
named by UTC time, operation and a short ID. `tmp/build-manager/README.md`
explains the other `tmp/` folders: `tmp/build/` for build trees and caches,
`tmp/evidence/` for checks run outside the Manager and `tmp/scratch/` for
throwaway files. Runs in older folders such as `tmp/test-results/` stay in
History and in this review, including runs saved one topic folder down, such as
`tmp/test-results/<topic>/<run>`.

A copied build tree in an evidence folder may hold the Git clones that its
build fetched, often patched in place. It can still be removed when every
commit in those clones is on their remote and none has a stash. A folder that
is itself a checkout, a linked worktree, or a clone with commits or stashes
found nowhere else stays protected: review it by hand.

Read the preview for paths, effects and exclusions before confirming. The
Manager rechecks protection and identity after confirmation. Active leases,
workflow holds, pinned files and unresolved outcomes can protect entries.
Retiring a run leaves other runs' holds and explicit pins in place.

**Size on disk** estimates allocated bytes. Check freshness and completeness,
and use **Item details…** or the optional **Show space chart** for more context.
**Available to review** estimates eligible files before live preflight. Actual
freed space depends on the filesystem.

### Clean up every project at once

**Bulk clean up…**, beside **Manager settings…**, analyzes every registered
project in turn. For each one it lists the project size, its rebuildable
caches (the same caches as **Clean up caches…**), its build outputs, its run
and test files, the total it can clean up, the space protections keep and why,
the size after cleanup and a recommendation. The caches include Xcode build data in
`~/Library/Developer/Xcode/DerivedData` left by build folders in the
project's `tmp/` that no longer exist. After the projects, cleanup also removes
the large kernel traces that Instruments and `xctrace` leave in the system
temporary folder once no recording is running. Build outputs are the prepared
builds, snapshots and working files that **Review cleanup…** could remove.
For projects that run build commands, they also include old workspaces from
plans that were never run, from failed or cancelled runs, and from before
storage tracking. Pinned, held, in-use and recent outputs are not counted.
They also include each completed run but the newest of its operation, such as
an older Simulator or Android build, whatever the project's count and age rules
keep after a run: cleanup removes its captured source and packages and keeps
its record and logs in History. A run that is open or held keeps its build. **Run & test files**
are the files **Remove bulky files…** could remove from saved runs and test
results: copied installers, logs, screenshots and recordings, and idle loose
test-result folders whole. Run outcomes, reports and receipts stay in History.

**Kept** is the space every protection still holds, and **Why kept** names the
largest reason. Hover either to see each reason's size, what to do about it and
the largest kept locations:

| Reason | What to do |
| --- | --- |
| **Written in the last day** | Nothing: it frees up once it is a day old. Analyze again tomorrow. |
| **Newest builds kept** | Nothing: the newest builds stay for retries and older ones free up as new builds replace them. |
| **Needed by a saved run** | Finish, deliver or retire the run in History. |
| **Contains Git work** | Review by hand: a checkout, a linked worktree, or a clone with commits or stashes found nowhere else. |
| **Pinned with .keep** | Remove the `.keep` file if the files are no longer needed. |

The status column gives the call for each project: what cleanup removes now
and, when protections keep more than that, what to do about the largest reason.
The totals at the bottom show the current space, the saved space, the space
left afterward and the space protections keep. The summary names the largest
single kept reason and its project. A project that cannot be read is marked **Could not
analyze**; hover its status for the reason. Hover any other status to see the
locations that would be cleaned.
While analysis runs, the row at the bottom shows the project and step, how many
files have been checked and the folder being checked, trimmed from its start;
hover it for the whole line. The bar moves through each project's storage
scopes, with a last share for simulators, and animates while files are counted
or the checkout is measured, since no total is known ahead.

After the projects, the **Simulators** section measures every iOS simulator
on this Mac and names its owner: the project that recorded it (**Shared
simulators** for the ones the Manager lends to tests), **Xcode
default** for the simulators Xcode creates for each runtime and device, or
**Unowned**. It lists recorded, unowned and booted simulators, and Xcode
defaults holding more than 200 MB, with their runtime, size, left-over app
copies from reinstalls and installed apps. **Call** says what to do: erase an
Xcode default that holds project apps, adopt an unowned simulator for its
project with `build-manager simulator adopt`, or wait for a booted one to shut
down. Bulk clean up never erases or deletes a simulator; use **Xcode › Devices
and Simulators**, or `build-manager simulator delete` for a recorded one.

**Include build outputs** and **Include run and test files** are on by
default. Removing build outputs means the next preparation takes longer, and a
retry or delivery that needs those exact files may no longer work. Removing run
and test files means a retry or delivery of those runs needs a new build, and
their screenshots and logs can no longer be opened. Turn either off and the
figures update without analyzing again. Run records, structured test reports,
published releases and installed apps are never part of bulk cleanup.

**Clean up … in N projects** opens a progress window that cleans each project
in turn and updates the space regained so far. Each project rechecks its files
before removing them, so anything in use, protected or changed since the
analysis is kept and listed in that project's status. **Stop** finishes the
folder being removed, then skips the remaining projects. When cleanup
finishes, the analysis runs again.

Use **Stop** to cancel a scan or to stop cleanup between entries. If a deletion
is already in progress, **Close** waits for that entry to finish. Check the
completed, skipped and failed entries after refresh. An incomplete deletion can
leave a partially removed tree.

[User guide](user.md)
