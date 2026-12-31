# Build Manager CLI

Use `build-manager` from the Manager's [installed environment](setup.md).
Without activation, use `.venv/bin/build-manager` on macOS/Linux or
`.venv\Scripts\build-manager.exe` on Windows. `python -m build_manager.cli`
uses the same interface with that interpreter. Use `build-manager --help` or
`build-manager COMMAND --help` for the complete syntax.

To run a plain `build-manager` from any shell, write a wrapper that runs this
environment with `.venv/bin/build-manager tooling --install-cli --confirm`. It
goes into `~/.local/bin` unless you give `--bin FOLDER`, and replaces only a
wrapper the Manager wrote. The result says whether PATH finds it, or which
earlier entry wins instead. `build-manager where` prints the Manager source and
interpreter a command runs, and `tooling --shared` reports under `path_cli`
when the `build-manager` on PATH runs another or a broken install, such as an
editable `pip install` of a deleted folder; having none on PATH is not flagged. Remove that install with
`pip uninstall -y build-deployment-manager` using its own interpreter.

## Discover the checkout and its work

```sh
build-manager list
build-manager inspect REGISTRATION_ID
build-manager capabilities --project REGISTRATION_ID
build-manager presets --project REGISTRATION_ID
```

Use the IDs returned by discovery. Project selectors accept a unique
registration ID, project ID, local name or checkout path. Omit `--project` for
the current selection. Put `--registry /private/config` before the command to
use a different registry, and use the same registry throughout a workflow.

`presets` returns each preset's saved choices under `saved`, unchanged, and
under `devices` the devices each preset delivers to: `field`, `platform`, `id`
and `name`, the name from Manager settings › Devices (`null` for a device that
isn't listed there).

| Command | Use |
| --- | --- |
| `add PATH [--name NAME]` | Register a trusted checkout and authorize its adapter. |
| `select PROJECT`, `locate PROJECT PATH`, `remove PROJECT` | Set the default selection, locate a moved checkout, or remove its registration. |
| `inspect PROJECT`, `capabilities`, `presets`, `history` | Read registration, advertised work, presets or saved runs. These commands do not call the project adapter. |
| `inputs` | Ask the trusted adapter for non-secret defaults and dynamic options. |
| `trust PROJECT` | Re-record a reviewed descriptor. Retained plans still require their original adapter identity. |

`select`, `remove`, `trust` and `inspect` also take the project as `--project PROJECT`, like the other commands.

## Prepare, inspect and run

Replace the example IDs below with the selected checkout's declared values.
Choose fresh plan and result paths.

```sh
build-manager plan --project REGISTRATION_ID --operation Check --target native \
  --backend Local --suite portable.contracts --revision working-tree --output /tmp/check-plan.json
build-manager show-plan /tmp/check-plan.json
build-manager run /tmp/check-plan.json --project REGISTRATION_ID --expect-identity PLAN_SHA256
```

`plan` prints the plan path and `identity`. Pass that digest to `run` to
reject changes after inspection. Without `--output`, `run` creates a fresh run
folder in the project's results, where History and storage cleanup find it; the
plan must belong to that checkout. An explicit `--output` can name any fresh
folder, but only runs in the results folders, or in a declared evidence folder
or one topic folder inside it, appear in History. Review the source, settings, commands,
prerequisites and external effects. Preparation runs trusted project code and
can capture source or perform project-owned housekeeping. `run` waits until
completion, cancellation or review. Plans with an overall external effect
require `--confirm`.

- For a combined workflow, use `journey` with `--goal validate` or `--goal deliver` and repeat the declared `--platform`, `--execution PLATFORM=BACKEND` and `--destination` values as applicable. Omit platforms for device-only delivery only when the project explicitly allows it.
- For a preset, use `plan --preset NAME --output PLAN` to inspect before execution, or `start --preset NAME` to prepare and execute. `start` creates a run under the project's current result root unless you supply `--output`. Use an explicit declared Build operation for the GUI's Build-only workflow.
- `--pattern TEXT` focuses the selected suite on the project's own test filter. Leave it blank to run the full declared suite. Projects that cannot honour a focused pattern reject it rather than broadening the run.
- `--release-tag TEXT` on `plan` or `journey` overrides the project's automatic release identifier. Leave it blank to keep the project's naming policy.
- Use repeated `--run-value NAME=VALUE` for declared non-secret inputs. Values are strings. A multi-value field can take a JSON array, for example `--run-value 'devices=["device-id"]'`.
- For a delivery preset, `--exclude-destination NAME` omits that selected destination for one run while retaining platform checks. Excluding every selected destination runs the preset's platforms as validation only, without delivery inputs; a preset with no test platforms is refused.
- `--suite ID` needs the suite in the project's `test_suites` for that operation and platform. A refused suite names what the project declares.
- To save a preset, use `save-preset NAME --file choices.json`. Use `--replace` to replace a private preset. See the [selection schema](../development/automation-api.md#saved-choices).

## Read outcomes and logs

```sh
build-manager status /tmp/check-run
build-manager logs /tmp/check-run --step check --tail-lines 40 --max-bytes 16384
build-manager history --project REGISTRATION_ID --limit 20   # 1 to 100 runs
```

Read `status` and its `failed_tests` sample first. For complete structured
evidence, use `status --full`. `status --project PROJECT` reads that project's
latest run instead of a run folder. For a run that's working or failed, `activity`
says what the Projects list shows. `text` is the short line (its step and time,
its class and place in line, or `Failed ·` and a reason), and `detail` has every
step and reason. `waiting` lists the run's places in the host-wide line:
`class`, `step`, `position` (1 goes next; `null` while only the project's own
limit holds it back), `reason` and `waited_seconds`. While an install waits for
someone to unlock or wake its device, `devices` lists `step`, `device`, `action`,
`reason` and `since`, and `text` leads with `Waiting for unlock`. Logs default to 40 lines and 16 KiB, with limits
of 1,000 lines and 64 KiB. If the step retried after infrastructure recovery,
the default log is the final attempt. Use `--recovery-log first`, `diagnose`,
`repair`, `readiness` or `second` for a captured earlier attempt or check.

History includes the registration's known result roots. Use the exact saved
path for runs outside those roots and for historical receipts.

## Review and continue delivery

CLI workflows normally pause for the review declared in the plan. After
`run` returns `awaiting_review`, inspect the saved outputs and destination.

```sh
build-manager review /tmp/delivery-run
build-manager resume /tmp/delivery-run --confirm --expect-identity PLAN_SHA256 \
  --approval-identity STEP=REVIEW_SHA256
```

Use the returned per-step review identity. Repeat the option for multiple
approved actions, or use `--approve-step STEP` after review to bind that step's
verified identity internally, the form `status` lists in `next_actions`. Name
each step in one form only; naming a step in both is refused, and the refusal
says which form does what. To close a paused run without delivering, retire it
(the `retire` next action) instead of cancelling, since nothing is running. When another branch failed, add
`--no-retry-failed` to continue only independently ready work. Read each
action's outcome even if the aggregate result stays failed. An unknown external
outcome needs reconciliation before replay.

A device install whose connection dropped can be settled with
`resume RUN --reconcile --confirm`, or with **Continue** in History, which asks
first. Plain `resume RUN --confirm` settles them too when every unknown step is
a device install. A resume that leaves steps unknown exits 1, and its result
names them in `needs_reconcile` (with `reconcilable`, the device installs among
them) and says what to run in `notice`. The Manager reads the device. The install counts as done only when the
app has this build's version and the device gave it a new bundle folder, which
shows the new copy replaced the earlier one. Otherwise it installs again: the
same app is installed in place and keeps its data. A matching build number
alone proves nothing, because an earlier build may share it. Uploads and other
provider actions have no reconciler; check them with their provider.

For selected Firebase, TestFlight and GitHub actions, a preset workflow can opt
into authorization at start. Use `plan --preset NAME --authorize-deliveries`,
inspect the resulting plan, then use `run --confirm --expect-identity PLAN_SHA256`.
`start --preset NAME --authorize-deliveries --confirm` offers the same policy
without a separate plan file. Required gates and artifact verification still
apply. Use the [review rules](workflows.md#execution-and-review) when choosing.

If `review` reports an engine change, inspect the previous and current engine
identities and actual changes. To accept the exact pair and reuse still-valid
evidence, pass the supplied `--engine-review-identity` to `resume`. A further
change requires another review.

| Task | Command to prepare a fresh plan |
| --- | --- |
| Retry an eligible device installation with the same app and device | `retry-device RUN --step INSTALL_STEP --output NEW_PLAN`. For supported Android recovery, add `--connection IP:PORT`. |
| Install the newest kept build of apps already on a listed device | `install-latest --device DEVICE_ID --all`, or `--app BUNDLE_ID`. This lists them; add `--confirm` to install. Repeat `--device` for more devices, `--exclude PROJECT` to leave a project out, and add `--no-open` so no app is opened afterwards. `--device-wait SECONDS` waits for a locked device. |
| Install the build one saved run made on a listed device, even if it doesn't have the app yet | `send-build RUN --project PROJECT --device DEVICE_ID`. This lists the run's builds; add `--confirm` to install. |
| Install the builds runs couldn't install because the device was locked or away | `install-pending`, with `--device DEVICE_ID` for one device. This lists them; add `--confirm` to install, and `--watch` to install each as its device comes back. See [pending installs](device-waits.md#install-pending-builds-later). |
| List device transfers running now and recently finished | `transfers`. Add `--cancel REQUEST` to stop one started directly. |
| Deliver eligible saved inputs to a new destination or recipients | `retained-delivery RUN --project PROJECT --destination ID --output NEW_PLAN`. Add declared recipient `--run-value` options as needed. |

`install-latest` needs no separate plan: each app becomes its own saved run, one
failure doesn't stop the next app, and the command exits with an error if any failed.
`--all` picks every app already on the device whose newest kept build is newer
than the one installed (a TestFlight or App Store copy is left alone). Add
`--include-new` for apps not on the device yet whose project has a saved preset
that lists the device. Those come from the newest passed run that kept a package
signed for it. An `--app` with no recorded install on the device comes from
such a run too, the same package `send-build` would send, listed with its
`kept_run`. An app with neither is listed under `missing`, and with `--confirm`
it's reported as failed while the other apps still install.

```bash
build-manager install-latest --device IPHONE_ID --device IPAD_ID --all --exclude Logistics --no-open --confirm --wait-minutes 120
```

With several devices, each listing or result is under `devices`, and the devices
are installed one at a time. `--exclude` takes a project's name or registration ID
and can be repeated. Without `--no-open`, an app opens afterwards on a device
whose Manager settings › Devices entry says to; the listing says so in
`opens_after_install`. A project that installs with its own tool follows that
tool's rules. `--wait-minutes MINUTES` (at most 1440) waits for each device
to be reachable and unlocked before installing on it, checking about every 30
seconds and only reading its state. Each device goes as soon as it's ready, so
one that's away doesn't hold up the others. A device still away at the end has
status `pending` with nothing installed, and the command exits 1.

Inspect each fresh plan with `show-plan`, execute it in a new run directory
with the required confirmation and complete any per-step review. Both commands
preserve the original evidence.

## Deliver every project that moved on

```bash
build-manager fleet --dry-run --exclude Logistics
build-manager fleet --exclude Logistics --confirm
```

`fleet` delivers every registered project whose checkout's HEAD has commits
since its last delivery, or that has never delivered. A delivery counts once one
of its delivery steps passed. `--project PROJECT` (repeatable) delivers those
projects instead, whatever their last delivery. `--exclude PROJECT`
(repeatable) leaves a project out. Both take a name or registration ID.

Each project uses its own saved preset: the one its last delivery used, or its
only delivery preset. Pass `--preset PROJECT=PRESET` to choose. A project with
several delivery presets and no saved choice is skipped and named. So is one
with a run still going, or whose checkout is missing.

`--dry-run` only lists. Each entry under `projects` has `project`, `action`
(`deliver` or `skip`), `reason`, `preset`, `revision` (the preset's source
choice), `head`, `dirty`, `destinations`, `devices` (with names, as in
`presets`) and `last_delivery`. Looking runs git without taking its index lock.

Without `--dry-run`, each project runs `build-manager start --project PROJECT
--preset PRESET` as its own process, with your `--confirm`,
`--authorize-deliveries` and `--device-wait`, exactly as if you'd typed it. They
all start at once, and the [host queue](#see-whats-queued) decides what
compiles, tests and installs when. Add `--jobs N` to start at most N at a time.
Each run is saved in its project's results, where you check it and push as
usual. `fleet` never commits or pushes. Each child's messages appear on stderr,
labelled with its project. `results` lists each run's `status`, `run`,
`plan_identity` and any `outcome`, `display_status`, `display_note` or `error`.
`display_status` is `passed_partial` when every run that didn't pass had a build
that passed and missed only deliveries; `status` and the exit code don't change. The command exits 0 when all
passed, 3 when the rest only wait for approval, 130 when cancelled and 1
otherwise. Ctrl-C reaches every run, and each cancels as it would on its own.

## Open a retained build

`launch RUN --list` lists the builds a saved run can open, with an index, the
step that built each one, where it opens and, for another operating system,
why it cannot open here. `launch RUN --index N` opens one; plain `launch RUN`
opens the run's only build when exactly one can open here. Progress goes to
standard error and the JSON result names what was opened. The same rules as
[the GUI](guided-ui.md#open-a-build) choose the simulator or emulator.

## Cancel a live run

Interrupt the original process for cooperative cleanup. From another terminal,
use `build-manager cancel RUN --confirm` for an admitted run, where RUN is its
run directory. It cancels the plan saved in that directory. To make sure it's
the plan you reviewed, add `--expect-identity PLAN_SHA256`: the plan identity
that `start`, `status` and the result's `plan_identity` show. That's the SHA256
of the plan's canonical data, not of the `plan.json` file. On a mismatch, the
error names the identity the run has. Add `--expect-attempt NONCE` to bind the
request to the inspected attempt. The response acknowledges the request. Poll `status` until cleanup
finishes. If the run is still waiting for admission, interrupt its controller.
A run paused for approval or already finished has nothing to cancel: to close
one you will not continue, retire it with `storage --retire-workflow` (see
below) or **Clean up this run…** in History.

A run whose controller died, for example when the disk filled, can stay recorded
as running with nothing left to cancel. Retire it with `--interrupted`. This
checks that no process holds the run's supervisor, cancel or workspace locks. It
then records its unfinished phases as `interrupted` and the run as `unknown`,
because a step that stopped mid-way may have had effects nobody recorded.

## Maintain a checkout and its results

| Task | Command |
| --- | --- |
| Read adapter-owned storage | `storage --project PROJECT` |
| Remove exact reviewed outputs | `storage --project PROJECT --delete 'GROUP=NAME' --confirm` |
| Retire a superseded run, or close one paused for approval without delivering, and release its holds | `storage --project PROJECT --retire-workflow NAME_OR_PATH --confirm`. For a paused run, `status` lists this command with the run's own project ID and path as the `retire` next action, and `cancel` names it when it refuses. |
| View or set the general Apple signing team that projects without their own inherit | `settings apple [--team TEAM \| --clear-team] [--style automatic]` |
| Set one project's own Apple team, or make it inherit the general team or profile style again | `settings apple --project PROJECT [--team TEAM \| --reset-team] [--reset-profile]` |
| List keys in a project's private settings that nothing declares any more; remove them, keeping their values in a receipt | `settings retire-keys --project PROJECT [--key KEY ...] [--apply]` |
| List a project's submodules and whether each is updated before plans; tick or untick them, or choose the branch each follows ([details](submodule-updates.md)) | `settings submodules --project PROJECT [--update PATH ...] [--no-update PATH ...] [--branch PATH=BRANCH ...] [--reset-branch PATH ...]` |
| Settle and retire a run whose controller is gone | `storage --project PROJECT --retire-workflow NAME_OR_PATH --interrupted --confirm` |
| Preview what retention removes now, or apply it | `storage --project PROJECT --retention`, then `--retention --apply --confirm` |
| Keep only each operation's newest completed run, whatever the project's limits | `storage --project PROJECT --retention --latest`, then add `--apply --confirm` |
| Write fresh runs to checkout-local `tmp/build-manager/runs/` | `set-results-layout PROJECT tmp` |
| Restore the descriptor result location | `set-results-layout PROJECT descriptor` |
| Edit the tracked app version through a supporting adapter | `set-version VERSION --project PROJECT` |
| Check optional project tooling or explicitly repair it | [Setup command and authorization](setup.md#check-or-repair-project-tooling) |
| Check the shared Node, Rust, Android SDK and JDK every phase uses, and whether inherited build tools such as ccache and cmake start; install the pinned Node and Rust when missing (a project that declares them in `host_tools` gets them installed by its next run) | `tooling --shared`, then `tooling --shared --update --confirm` |
| Make a plain `build-manager` on PATH run this Manager | `tooling --install-cli --confirm [--bin FOLDER]` |

The version command edits project-owned metadata through a supporting adapter. Review the resulting source change before packaging.

Reopen existing GUI tabs after switching result locations. History keeps both
locations. An optional maintenance action saves `storage-maintenance.json`
beside the workload result. A maintenance warning has its own outcome. Use
[storage review](workflows.md#manage-build-storage) for cleanup scope and
[command scratch retention](../development/project-integration.md#command-scratch-retention)
for the command-project policy.

## Manage project iOS simulators

Run a test on a shared simulator the Manager lends instead of creating one per
run. `simulator lease` picks or creates the simulator, boots it, runs the
command, then uninstalls what the command installed, resets the keychain and
shuts it down. Projects share these simulators, so they stay few and small.
Create a simulator for a project only when it must keep its state between
runs, such as one a person reviews by hand; never use `xcrun simctl create`, and
don't install project apps on Xcode's default simulators.

| Task | Command |
| --- | --- |
| Run a command on a shared simulator | `simulator lease [--family iphone\|ipad\|duo] [--device-type TYPE] [--runtime RUNTIME] [--fresh] [--project PROJECT] -- COMMAND…` |
| Hold a shared simulator until stdin closes | `simulator lease --hold [--family …] [--device-type TYPE] [--runtime RUNTIME] [--fresh]` |
| List the ledger, every simulator's owner and the active leases | `simulator list` |
| Create a recorded simulator | `simulator create NAME --device-type TYPE --runtime RUNTIME --project PROJECT [--purpose TEXT]` |
| Record an existing unowned simulator as a project's | `simulator adopt UDID --project PROJECT [--purpose TEXT]` |
| Shut down and delete a recorded simulator | `simulator delete UDID --name NAME --confirm` |

The leased command gets the device in `BUILD_MANAGER_SIMULATOR_UDID`, and
`{udid}` in any argument becomes the UDID. `--family` picks the newest plain
model, such as iPhone 17 or iPad (A16), on the newest available iOS runtime;
pass `--runtime` when a project pins one. `--fresh` erases the simulator before
the command and again after it, for tests that change device settings.
`--hold` takes no command: it prints the lease as one JSON line and keeps it
until its standard input closes, for tooling that uses the device from its own
process.
When every shared simulator of that profile is busy, the lease waits up to
`--timeout` seconds (30 minutes by default). The command's exit code is the
lease's exit code.

Commands the Manager runs find it in `BUILD_MANAGER_CLI`, so project test
scripts call `"$BUILD_MANAGER_CLI" simulator lease … -- …` without knowing where
the Manager is installed. When you run such a script by hand, set
`BUILD_MANAGER_CLI` to this checkout's `.venv/bin/build-manager`.

`simulator list` reads CoreSimulator's files and does not run simctl. Each
simulator's owner is `recorded`, `xcode-default` or `unowned`. Adopting refuses
Xcode defaults and simulators that already have a record.

`delete` erases the simulator's apps and data, which cannot be undone. It deletes
only simulators in the ledger, and NAME must match the record. Take the device
type and runtime identifiers from `xcrun simctl list devicetypes` and
`xcrun simctl list runtimes`.

## See what's queued

```bash
build-manager queue
```

This shows the host's load state (`quiet`, `normal` or `busy`) and, for each
work class, its capacity, how many jobs it admits now, which projects hold its
slots and who's waiting. Each waiting job shows its project, step (or slot
command), priority, its `position` in line as admission ranks it (1 goes next;
`null` while only its project's limit holds it back), how long it has waited and why: `2 running, 2 allowed now`
when the class is full, fewer allowed than its capacity while the host is busy,
`2 ahead in line`, or `MyProject allows 1 at once` for a project's own limit. A job is in line from its first wait, so its age counts
for aging from then, and a job only its project's limit holds back never keeps
another project waiting. `idle_steps` lists the steps waiting on a device or
App Store Connect: they hold no slot, so they aren't in any class's `running`
(see [waits](device-waits.md)). It also lists
booted simulators with why each is kept, or `due:` when the next reaper pass
will shut it down. Looking changes nothing; `--no-devices` leaves the
simulators out. A slot held by a run on a Manager from before the waiting line
shows its project as `unknown`.

## Shut down idle simulators

```bash
build-manager reap --dry-run
```

This lists each booted simulator, and each running Manager VM under `vms`, with
why it's kept, or why it would be shut down. Without `--dry-run`, it shuts down
the ones idle past their timeout. VMs are shut down cleanly, never forced. Runs
and `slot` jobs also start a pass, at most every 5 minutes. See
[idle simulators](configuration-files.md#shut-down-idle-simulators) for the
timeouts and the never-reap list.

## Share the host with ad-hoc jobs

`--priority low|normal|high` sets the job's place in line, and `--project`
names whose fair share it counts against. Both default to the running step's.

Heavy work outside a run, such as a hand-started check, a lane script or a
test suite run by hand or by an agent, queues with every run and project for a
host-wide slot of its work class. Run ad-hoc test suites this way, so they wait
their turn when the host is busy instead of slowing every run:

```sh
build-manager slot --class test -- .venv/bin/python -m pytest -n auto
build-manager slot --class metal-check -- ./run-check.sh Retail
build-manager slot --class compile --wait 600 -- cmake --build build
```

The classes are `compile`, `metal-check`, `test`, `simulator`, `device` and
`io`. A job that starts while the host is busy gets the same parallelism caps
as a run's steps, such as `BUILD_MANAGER_JOBS`. The
command runs once a slot is free, with `BUILD_MANAGER_SLOT_CLASS` set to its
class, and the slot command exits with the command's code. Stdout is left to
the command, so `slot -- CMD | parser` works; the slot's own JSON record goes to
stderr. With `--wait
SECONDS` it gives up after that long, without running the command, and exits
75. A slot is an operating-system file lock, so a job that is killed frees it
at once. `BUILD_MANAGER_SLOT_HELD` lists every class the command and its
ancestors hold, so a nested request for one of them, such as a run started with
`slot --class metal-check -- build-manager run …` whose step asks for
`metal-check` again, runs in that slot instead of waiting on itself. A script that cannot wrap one command can
run `slot --class CLASS --hold`, read the one JSON line it prints once the slot
is held, and keep its stdin open; closing stdin releases the slot. Leases still
pick which simulator a job uses: see `simulator lease` above.

How many jobs of each class may run at once is set per computer in
[`resources/scheduler.json`](configuration-files.md). Run steps queue in the
same slots, so a lane job and a run's build wait for each other.

## Scaffold and check a project

`init PATH --name NAME --project-id ID` lays out a new project the standard way
and writes only missing files; see [Adding a project](../development/adding-a-project.md).
Use [Command projects](../development/project-integration.md#command-projects)
for `init-project`, descriptor syntax and the required public source inventory.
`check-project --project PROJECT` checks the registered adapter, including its
settings or tooling preflight. Adding `--prepare` asks it to prepare every
advertised combination. Preparation can create snapshots or prune eligible
outputs. A command project prepares a plan for every operation by default
(`--no-prepare` skips it) and removes each capture when the check ends. Nothing
runs those plans. Workload execution and native acceptance are separate steps.
The status is `passed`, `passed_with_warnings`, `not_checked` (no plan was
prepared, so the build procedure is unchecked) or `failed`. Only `failed` exits
1, unless `--strict` is given, which exits 1 for anything but `passed`.
A project that declares Apple signing and ships through TestFlight or the App
Store gets `apple_distribution`. This is `signing check-profiles --distribution`
for each of its bundles, iOS and tvOS. A fault in an installed App Store
profile is a warning, so `--strict` fails on it: the wrong team or app ID, an
expired profile, or a missing declared capability, App Group or iCloud
container. A bundle with no installed App Store profile is only listed in
`not_installed`, with a `note` naming the two fixes. The first automatic export
or a download fixes it. Nothing is created or downloaded.
`settings_problems` lists settings that can't work together. One case so far:
`auth.key_reference` is an App Store Connect key file Apple named for one key ID
(`AuthKey_<ID>.p8`), while the account file in `auth.testflight_reference` names
another key ID. Every request would then be signed with the wrong key and refused
("Auth error"). The same applies to an account file whose own `key_path` names
another key. It's a warning naming the fix: clear `auth.key_reference` so the
account's own key file is used, or choose the matching file. Project settings
shows the same line under the key field and clears it as soon as the pair agrees.
For a command project it also checks each operation's executables. An operation
whose executable is missing is listed in `unavailable`, with its executables in
`missing` and each operation's state in `operations`, while the project stays
ready. The project fails the check only when no operation can run, or when an
operation its journey builds with cannot. The app flags those operations in the
operation picker and on the project's setup card.
It also reads the Python files each command step runs, and the project modules
they import, for names nothing defines, such as a misspelled variable in a
device-only branch. These come back in `undefined_names` as a warning, with
status `passed_with_warnings`. Each prepared plan is also checked on its
captured source, which catches a file the capture leaves out. The check also
compares the checkout's tracked files, submodules included, with
`commands.source` and warns about any outside it and outside
`commands.excluded` (`source_coverage`). A plan records the same warning in its `source`, shown in
Review and on stderr before `plan`, `run` or `start` begins. Modules that star
import, write `globals()` or define a module `__getattr__` are skipped.
Each prepared plan also lists, under `work_classes`, the host-wide
[work class](../development/project-integration.md#work-classes) each step
queues in and where that class came from.
A current-files plan also warns, in Review and on stderr, when a submodule is
checked out at a commit other than the one the project records for it, such as
a commonUtils update not yet committed: the build uses the recorded commit
(`moved_submodules` in the plan's `adapter`).
When Project settings tick submodules for updates, `plan`, `journey` and
`start` first update them and commit their pins, print one line per submodule
on stderr and return the outcome as `submodule_sync`; see
[Keep shared submodules current](submodule-updates.md#see-what-happened).

## JSON and exit codes

Responses carry `cli_schema: 1`, `command` and `ok`. Errors carry
`error.code` and `error.message`. `--help` prints help text. With
`--events` on `start`, `run` or `resume`, stdout emits JSONL event
envelopes followed by the final result. Use `--event-format compact` for
incremental test inventories. See the [event protocol](../development/automation-api.md#execution-and-evidence).

Stdout holds only these JSON records. While a command runs, anything else that
writes to stdout goes to stderr instead: a child process such as Xcode refreshing
a profile during `plan`, a tool installer, or a library. `slot` and `simulator`
are the exceptions, because they hand stdout to the command they run.

Scripts should parse stdout only, and read failures from the record: `ok: false`
with `error.message`. Don't merge stderr into stdout (`2>&1`). After a failure, the
readable `[ERR] build-manager | …` line on stderr comes after the JSON, so the
merged stream's last line isn't JSON.

A failed `plan`, `journey`, `run`, `resume` or `start` also keeps its reason in
the Manager's own log, `logs/cli-failures.jsonl` in the configuration folder
(`~/Library/Application Support/BuildDeploymentManager` on a Mac). Each line holds
the UTC time, command, project (the run's own project ID when it has a run
folder, so a `resume` names it too), error code, message (redacted) and the run
folder's full path. A run paused for approval isn't a failure and isn't kept. A
one-off failure keeps its reason there even when the script that ran it kept
nothing. The log is bounded: past 256 KiB it becomes `cli-failures.1.jsonl`,
replacing the previous one, so the two files never exceed 512 KiB. A log that
can't be written never changes the command's outcome.

| Exit code | Meaning |
| --- | --- |
| 0 | The command succeeded. For `run`, `resume` and `start`, the workload passed. |
| 1 | A request or run failed, or an external outcome is unknown. `check-project` also returns 1 when its status is failed, or under `--strict` when it is not passed, and `tooling` when the project tooling is not ready. |
| 2 | Invalid arguments: command syntax, or an argument combination the command rejects before doing any work (`error.code` is `invalid_arguments`). |
| 3 | Awaiting review. |
| 130 | Cancelled. |

A successful `status` means the evidence was readable. Read its `status`
field for the recorded workload outcome.

Failures are also written to stderr as readable log lines, so stdout stays
valid JSON:

```text
[ERR] build-manager | status: Saved result is missing.
```

Lines are coloured only on an interactive terminal, and not when `NO_COLOR`
is set. An unexpected internal failure uses `error.code: internal_error`,
logs `[CRT]` and prints its traceback. Set `BUILD_MANAGER_TRACEBACK=1` to
include tracebacks for ordinary request failures too. The command line never
opens windows; error popups belong to the desktop app.

### Locked or sleeping devices

An iPhone or iPad install is always tried first, locked or not. If the device
refuses because it has not been unlocked recently, or it is asleep or off
Wi-Fi, `start`, `run` and `resume` don't wait by default. The step fails at
once with nothing installed, and the result lists each such device in
`device_actions`:

```json
{"device_actions": [{"step": "install-ios-device-2-YAGI-IPAD", "device": "YAGI-IPAD",
  "udid": "00008027-001511563611002E", "reason": "not_unlocked_recently",
  "action": "Unlock YAGI-IPAD and keep it awake",
  "next_actions": [
    {"id": "resume-after-unlock", "argv": ["build-manager", "resume", "RUN", "--confirm", "--expect-identity", "SHA256"]},
    {"id": "resume-and-wait", "argv": ["build-manager", "resume", "RUN", "--confirm", "--expect-identity", "SHA256", "--device-wait", "600"]},
    {"id": "install-pending", "argv": ["build-manager", "install-pending", "--device", "00008027-001511563611002E", "--confirm"]}]}]}
```

When the build passed, the result also has `pending_installs`, one entry per
device that was locked or away (an install its connection step found
unreachable is one too), and `outcome: install_pending` when they're all the
run missed. `status` stays `failed`. The summary also says `build_passed`, and
`display_status: passed_partial` with a `display_note` such as `Not installed on
YAGI-IPAD (unreachable); install pending` when the run fell short only at its
deliveries (the window shows **Passed\***). See
[waits and pending installs](device-waits.md).

`reason` is `not_unlocked_recently`, `not_unlocked_since_boot` or
`unreachable`. Ask the person to do `action`, then run a `next_actions` argv.
With `--events`, a `{"type": "waiting_for_device", ...}` event with the same
fields (plus `phase` and `wait_seconds`) arrives once per device per run. Pass
`--device-wait SECONDS` (at most 3600) to wait for the unlock instead. The step
then tries again when the device looks ready. The command line never raises a
desktop notification, popup or sound for this.

[User guide](user.md)
