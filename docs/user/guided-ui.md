# Guided UI

## Home

The window opens on **Home**. Under the top row (**Bulk clean up…**, **Manager
settings…** and **?**) it has two tabs: **Projects** and [**Devices**](#devices).

### Projects

The **Projects** tab's left list shows every registered project in
three columns: **Project**, **Last success** (how long ago its newest completed
run started; **Never** before the first) and **Last run** (whether its newest run
completed, or what it's doing while it works). A working run shows its step and
how long it has run, such as `Build · 3 min` or `Install on iPhone Duo · 1 min`.
A run waiting for a shared slot shows its class and place in the host-wide line,
such as `4th in line · compile slot · 6 min` (`Next in line` when it goes next,
`Held by project limit` when only the project's own limit holds it back), with a
grey dot. `Mac busy` means the host's load allows fewer slots than the class has.
An install waiting for someone to unlock or wake its iPhone or iPad leads with
that, such as `Waiting for unlock · YAGI-IPAD · 4 min`, with an amber dot, and
the tooltip says what to do. It goes back to the step's own words once the
device is tried again. A failed run shows a short
reason, such as `Failed · The signed app does not check out…`. Hover over it for
every step, each wait's reason and the whole failure message. Runs started from
the command line or another Manager window show the same, from the run's own
record and the host's line, every 10 seconds while a run works. The dot beside the
last run is blue while running, green after a completed run (**Completed\*** too:
the build passed but a delivery didn't finish; see
[build passed, delivery incomplete](workflows.md#build-passed-delivery-incomplete)), amber when a run
needs approval or was cancelled, red after a failure and grey before the first
run. The list sorts by **Last success**, newest first; click a heading to sort
by another column. Hover over a time or outcome for the date and operation.
A run that is still being prepared shows as **Preparing**. A run whose process
stopped without finishing shows as **Interrupted**.
Select a project to see its checkout path, a **Latest run** card (outcome, when,
how long, and how many runs completed in the last 30 days), its **Open runs** and
its **Run history**.
**New run…** offers **Custom run**, which starts from the project's defaults,
and the project's saved presets. Each run opens in a window of its own; asking
again for an untouched run brings its window back. Double-click the project for a
custom run. Double-click a saved run to read its results in its own window. A run still in progress, including
one started from the CLI, shows **● Live** and updates as that process saves its
progress; viewing never takes the run's locks, so it cannot slow or block it.
History lists each run's preset; filter by it beside the search. Click a column
heading to sort; newest runs come first. Right-click a
run to open it, show its folder, open one of its builds without opening the run
(see [open a build](#open-a-build); progress shows below the list), or **Clean
up this run…**, which opens storage cleanup with that run selected; pinned,
held and active runs are kept.
**Clean up…** opens the same cleanup for the whole project.
Right-click a project, or use **Open a build** above its history, to open the
newest build of each kind from its recent runs (each shows how old its run is)
or to start the app with the checkout's own launch script for this system.

**Disk space…** shows what the project takes on disk: **Git history**, **Saved
runs**, **Other tmp files** and **Checkout files**, with each share. Switch between the
**Radial** view (rings of nested folders) and the **Treemap** view with the icons
at the top right;
double-click an item to look inside, and **↑ Up** to go back. It opens on
**Everything**: the checkout together with what the project uses outside it,
namely its tools cache and what all projects on this Mac share: iOS simulators,
Android emulators, Xcode DerivedData and iOS DeviceSupport, Gradle caches and
the Manager's storage index. Choose **In the checkout** or **Outside the checkout**
to see one side. Items are listed largest first; click a column heading to sort
another way. Measuring only reads, and does not follow links.

iOS simulators are grouped by owner:

- **Recorded by projects**: created or adopted through the Manager.
- **Xcode default simulators**: created by Xcode for each installed runtime.
- **Unowned simulators**: made by hand or by a script that bypassed the
  Manager.

The summary at the top counts unowned simulators and their size. Each simulator
shows its **Dead app copies**: old copies of apps left behind when an app is
reinstalled. Erasing a simulator in Xcode reclaims them. The Manager never
deletes, erases or boots a simulator from this window. Review unowned ones in
Xcode › **Devices and Simulators**.
**Project settings…** and **Add project…** are there too. If a checkout cannot be
read, **Locate checkout…** appears.

#### Active simulators and emulators

When a project has simulators or emulators running, they are listed above its
run history. The list includes one the project borrowed from the shared pool,
one running its app and one used by a tool from its checkout. Click one to watch
its screen in a small view-only window that updates about once a second. To use
a simulator, choose **Open in Simulator** there or in its right-click menu.

### Devices

The **Devices** tab lists the shared test devices from **Manager settings ›
Devices**, with **Apple** and **Android** tabs when you have both. **Build status** summarizes source differences and unknown
comparisons, and **Reachable** shows whether the device can be reached now.
Select a device to see:

- **Connection**: connected by USB, on the local network, connected by Wi‑Fi
  debugging (Android) or not reachable.
- **IP address** and **Network name**: the device's addresses on the local
  network, found from its Bonjour name (iOS) or from adb (Android).
- **Model**, **System**, when Xcode last saw it and whether the app opens after
  an install.
- **Builds on this device** shows the version, when its package was **Built**,
  and when it was **Installed** on this device. Hover over either age for the
  date and time. Build age is available when the Manager can match the package
  to a saved build. **Status** compares it with the latest recorded delivery of
  that app on the same platform. **Same source**
  means both builds captured the same files, even if a rebuild for another
  device produced a different package. **Source differs** means the captured
  files changed, and **Source unknown** means the saved records cannot establish
  a match. Hover over the status for both packages. **Install source** shows
  whether the copy came from Build Manager, TestFlight, the App Store or
  another development tool such as Xcode.
- **Transfers** lists the apps being sent to any device now and those recently
  finished, whether they were started here, by a run, in another window or from the
  command line. Select one to read why it failed or what it waits for.
  **Clear finished** empties the list only. **Cancel transfer** stops one sent
  directly from this page, a run or the command line; cancel an install that
  belongs to a larger run from that run.
- **All devices** shows every app against every device. Right-click a cell to
  send the latest build there, or double-click it to open that device.

A development copy on a device stops opening when its signing expires. **Status**
says so during the last 14 days. Selecting a project in **Projects** also
warns when its newest TestFlight build has 14 days or less left (Apple expires
them after 90) or its App Store signing profile 30 days or less.

To be told when a run or transfer finishes, fails or needs an unlock, turn on
**Manager settings › General › Notifications**. They're off by default and
appear only while the Manager is open.

#### Install the latest build

Right-click an app under **Builds on this device** and choose **Install latest
build** to send its newest kept build to that device. Nothing is built, and the
app keeps its data. Right-click a device and choose **Install newer builds** to
update every outdated app on it, one after another. If one fails, the others
continue.

To put an app on a device that doesn't have it yet, right-click a finished run in
**Run history**, or open the run, and choose **Send to device…**. Devices without
the app come first. Tick one or more and choose **Send**.

- Only builds from runs whose checks passed count as the latest.
  **Send to device…** offers any build the run kept.
- The Manager keeps a copy of each app's newest installable build, so cleaning up
  a run doesn't remove it. An older build that cleanup removed can't be sent;
  build the app again.
- A build made before a device was listed may not be signed for it. New builds
  cover every listed device that Xcode can register.
- The Manager asks before replacing a TestFlight or App Store copy, and never
  includes one in **Install newer builds**.
- If the device is locked, the install waits up to 10 minutes for it.
- A copy runs for as long as data keeps reaching the device, so a large app over
  Wi-Fi can take its time. **Transfers** shows how much was sent. If almost
  nothing arrives for 10 minutes, the copy is stopped and tried again, up to
  three copies in all. A whole install step ends after 4 hours. For Android, and
  where progress can't be read, the limit is 10 minutes, or longer for a large app.
- An install continues if you close the Manager, and is saved in the project's
  run history.

Install records come from the projects' saved runs, so deleting a run removes
its record. When the Manager can read an Apple device's installed app list,
it shows apps from registered projects and labels those without a matching
receipt **On device**. Reachability is checked again every 30 seconds while
the tab is shown, and with **Refresh**. **Manage devices…** opens **Manager
settings › Devices**.


## Run tabs and project controls

Above the run tabs, a Manager row holds what applies to every project:
**Add project…**, **Manager settings…** and **?** for searchable Help. A run
window works on one project and is titled by the project and its preset, for
example **Logistics (Full Testing, Release and Build)**, or **(Custom run)**.
Project settings and the project's **⋯** menu are on Home.
Use **+** to open another run for the same or a different project. Drag a tab
out to detach it and use **Dock to Main Window** to return it. The main window
keeps one tab attached. Busy tabs keep their selected project until work and
cleanup finish.

### Closing a run window or quitting

Nothing is lost without asking. An untouched draft closes straight away. A
draft with choices in it (platforms or destinations ticked, an edited preset or
a reviewed plan) asks **Discard** or **Keep editing**. Closing the window of a
run that is going does not stop it: the run continues, stays under **Open runs**
on Home, and double-clicking it there brings its window back; once it ends, the
window closes and the run is in Run history. A finished run's window just closes.

Runs are separate processes, like runs started from the CLI, so they can outlive
the Manager. Quitting while runs are going offers **Quit and keep running** (the
default), **Stop runs and quit** or **Don't quit**. Runs left going show as
**● Live** in Run history when you open the Manager again. A plan being prepared
runs inside the Manager, so quitting cancels it.

In **Project settings…**, the sidebar is the only navigation: a heading such as
**Delivery** opens its first page. Grey italic text under a field describes it;
**Source** says where the value comes from, and **Reset** appears only when the
value overrides an inherited one. **Project settings…** also holds the project's maintenance buttons, shown only
for projects that support them. **Test connections…** prepares a read-only plan
in the tab that checks the saved keys and logins reach App Store Connect,
Firebase, Google Play and GitHub; nothing is built or uploaded. Use it after
changing an account and before a release. **Project tooling…** checks or repairs
the project's own interpreters and pinned tools. Both wait until unsaved edits
are saved or cancelled.

On Home, the **⋯** beside **Project settings…** holds **Locate moved checkout…**
and **Remove from this list…**; removing keeps the folder, settings and saved
results. [Storage review](workflows.md#manage-build-storage) is **Clean up…**
beside the run history.

**Manager settings…** (⌘, on macOS) holds what every project shares: text size
and local test worker limits, accounts and keys, test machines and physical test
devices. Its arrow opens a page directly. Projects pick accounts, machines and
devices from these lists. **Manager diagnostics…** in the same menu lists reports
from earlier Manager sessions. A notice appears beside **Add project…** for a
recorded error or when diagnostic recording needs attention.

## Choose work

The tabs decide what the run does; there is no separate work type to pick.
Selecting a destination in **Delivery** makes the run a delivery: it runs the
selected platforms' checks, then packages and delivers. Without destinations,
**What to run** on the **Platforms** tab chooses:

| What to run | What it prepares |
| --- | --- |
| **Checks and tests** | Tests or checks for the chosen platforms. Operation-specific suites are shown when the project offers them. |
| **Build only** | A declared Build operation that produces artifacts without tests or delivery. |
| **Project operation** | The project's named operations and backends, including Package where offered. Package can have its own gates. |

Start with a **Preset** or choose **Custom run**. Presets live in the Manager's
registration for the project (see [configuration files](configuration-files.md)),
never in the project checkout. Change a preset's run by
editing its tabs. Preset names cannot contain "&"; write "and". The Manager
remembers the last choices per checkout. Changes to the draft are **Overrides
for this run** until you explicitly save them in the preset menu.

| Preset action | Result |
| --- | --- |
| **Reset overrides** | Reload the selected preset. |
| **Save as new preset…** | Save the current choices as a new preset. |
| **Save changes to selected preset…** | Replace the selected private preset after confirmation. |
| **Delete preset** | Remove the private preset and keep the current draft. |

Loading a preset invalidates the previous plan review. Execution approval is
given when you review a plan or a saved action.

- **Source** selects **Current files**, **Latest commit**, or a **Specific commit, branch or tag**. Current files may include edits if the operation supports them. Latest commit selects HEAD and excludes working-tree edits. The project checks source policy during preparation.
- **Platforms** sets the platforms and execution locations. Projects with an integrated workflow can offer multiple platforms. Other operations use one target and backend. Resolve unavailable choices explicitly.
- **Delivery** groups destinations under headings and shows fields for selected recipients. Each destination keeps a one-sentence description; hover over it for the full text. Settings that still hold their saved value (from the project or the preset) fold into one **Saved settings** line. Select **Change…** to edit them; a changed value stays visible. Per-run text, such as the message for testers, is always shown. Deselecting a destination excludes its inputs from this run. Add any required platform shown for a selected destination.
- **Options** holds applicable per-run values such as a focused test pattern, build number override or release identifier. Opening it shows the next build numbers the project would reserve. Persistent defaults belong in **Project settings…**.

Some project operations also show **Signed** and **iCloud sync**, both on by
default and saved with the preset. Turn off **Signed** for a build without your
Apple team's signature; it has no iCloud sync, so that switch is greyed out and
keeps its value for later. Deliveries are always signed.

**Source**, **Platforms**, **Delivery** and **Options** stay at the top while their page scrolls.

The overview shows proposed work. Select a card to open its matching input.
Hover over a card, or focus it by keyboard, to trace prerequisites and downstream
work. Use **View** to change orientation or enable **Follow mouse**, and **Fit**
or zoom to inspect a dense map. Requirement buttons open the relevant input.
**Next: review plan** resolves the exact commands and dependencies.

If the plan cannot be prepared, a window opens with the error and its full
traceback. **Copy diagnostics…** prepares a redacted report. The same window
appears when a run cannot start, a saved run cannot be read or a result cannot
be verified. Failing tests are not shown this way: they stay in **Progress and
results**.

## Review plan

Check the source, execution hosts, settings, artifacts, destinations and the
authorization summary. A device list, such as a preset's iOS devices, shows each
device's name from Manager settings › Devices before its ID. **Build & Package** shows newly prepared outputs and
declared retained inputs. Selecting a card updates the persistent side pane.
Use its step selector for details while the workflow overview stays open.

Preparation runs in the background. Use **Cancel preparation** and wait for it
to stop if you need to interrupt it. Changing choices invalidates the in-flight
review. Resolve any preparation error before starting. When ready, choose
**Run reviewed plan** or **Start reviewed workflow**, as offered. Check what that
button authorizes in [execution and review](workflows.md#execution-and-review).

## Progress and results

The header leads with the outcome: a coloured badge (**Running**, **Passed**,
**Passed\*** when the build passed but a delivery didn't finish, **Failed**,
**Needs approval**, **Check outcome**, **Cancelled**) beside the step
counts and active time. A saved run also shows its name and local start time.
When a run ends with a failure, its first failed step opens in the side pane.
**Run details** expands the source, execution hosts and destinations that ran.

The left pane opens on **List**: workflow cards with their steps, each with its
state and time. **Map** shows the same steps as the dependency map, and
selection carries over between the two. **Next failure** (or the F key) jumps to
the next failed step. When a step fails because of a test, **Summary** names the
failing test and shows its full traceback. **Tests** lists failed and erroring
tests first and opens the first one with its traceback.

The footer offers one filled next step, such as **View problems**, **Review
and continue this run…** or, after a successful build, **Launch build…**
([open a build](#open-a-build)). **Open results folder…** appears there when it is the
next step; otherwise it is in **More**, with **Prepare delivery from saved
run…** where the project offers it.

Select **Summary**, **Tests**, **Logs** or **Artifacts** above the side pane to
switch evidence for the selected card or step.

| View | What to check |
| --- | --- |
| **Summary** | Final outcome, blocked prerequisites and the next action. For a failure, start here. Its collapsible **Technical evidence** section holds the saved step record, run report, or the separate storage maintenance result, when available. |
| **Tests** | Declared cases, outcomes and reported timings. Search or filter by outcome and, when the report includes stage metadata, by Smoke, Regression, Extended or Unspecified. Filters change the visible results only. |
| **Logs** | Output captured for the selected step. A saved log can be missing after storage cleanup. |
| **Artifacts / Deliveries** | Packages, recipients, action outcomes and available receipts, when present. |

### Open a build

When a build step passes, the run offers to open what it built, from a live
run or a saved one:

| Build | Where it opens |
| --- | --- |
| macOS app (a ZIP holding a `.app`) | On this Mac |
| iOS Simulator app (a ZIP or IPA holding a simulator `.app`) | In an iOS Simulator |
| Android APK | In an Android emulator |
| Linux or Windows program (an `.AppImage`, ELF program or `.exe`, alone or in a ZIP) | On that system only, when the Manager runs there |

The quickest way is to right-click the project in **Home**: it lists the
newest build of each kind across the project's recent runs. Right-click a run
in **Home › Run history** for that run's builds, under **Open a build**. In a run window, use **Launch
build…** in the footer for the whole run, or right-click a card or step in
**List**, or a package in **Artifacts**. Select a card or step in **List** or
**Map** and **Summary** also offers that selection's build, such as **Open
Sarahmon in iOS Simulator**. In **Map**, the build's card also carries
**Launch app**, **Open in Simulator** or **Open in Emulator**. When a run (or
one card) produced several builds, the button offers a menu of them. In
**Artifacts**, select a package and use its **Open …** button. A Linux or
Windows build listed on another system says so; the Manager does not start a
virtual machine to show it.

A desktop project whose checkout has launch scripts beside it, such as
`LaunchFoo_MAC.command`, `LaunchFoo_WIN.bat` or `LaunchFoo_LINUX.sh`, also
offers **Launch Foo from its checkout** in Home. Only the script for the system
the Manager runs on is listed. It runs the checkout's current source, not a
saved build: a `.command` opens in Terminal, a `.bat` in a console window and a
Linux script in a terminal emulator when one is installed.

The Manager checks the saved file against its recorded checksum, then unpacks
a copy into its own cache (the five most recent builds are kept), so the run
and its evidence are unchanged. The iOS Simulator used is one of Xcode's own:
the one already running, otherwise the one you used last that fits the app
(iPhone or iPad, minimum iOS). Shared test simulators and project simulators
are never used. An Android build goes to an emulator you already have running,
otherwise your most recently used one starts; Manager test emulators and
physical phones are never used. If an app with the same package but a
different signature is already installed there, the Manager reports it instead
of removing it. Device builds go to phones through a reviewed delivery.

The workflow cards beside these tabs show live or saved state, dependencies,
waiting reasons and step durations. Switch between **List** and **Map**, then
select a card or step to scope the evidence tabs to it.

The progress count includes finished failed or skipped steps. Step durations can
overlap. Active run time accumulates across attempts and excludes time between
attempts waiting for approval. Test case times come from project reports.

**Cancel active work** requests cooperative cleanup. Wait for the recorded result
before deciding [what to retry](workflows.md). If a test passed after an opted-in
infrastructure repair, its step inspector shows the attempts and where to find
the original failure and recovery evidence.

## Project History

On **Home**, select the project and open a run from **Run history**. The saved
result opens in its own window, so the current run is never replaced. Opened
results keep each test's time and its failure message or traceback. Use **Open saved result file…** if the evidence is
outside the listed result folders. Reading evidence does not resume a run.
Continuation, retained-input delivery and device retries each have their own
review action when the project and saved evidence support them.

## Project settings

**Project settings…** applies to the selected checkout. Use **Run defaults** for
general run defaults (shown only when a project has any), **Environments & tools** for runtimes and hosts, **Builds & signing**
for version and signing inputs, **Delivery** for each provider's account choice and project defaults, and **Advanced** for
other project fields. Search matches section names as well as fields. **Show
value sources** identifies where an effective value comes from. Where offered,
resetting an override previews the inherited value and applies it on **Save**.
Tracked values and protected identities can be read-only or have a dedicated
edit action. Use field **Help** or [delivery setup](delivery-setup.md) for
provider IDs and credential references.

**Builds & signing › Submodules** lists the checkout's submodules. Tick one to
update it to the newest commit of the branch it follows before each new plan;
see [Keep shared submodules current](submodule-updates.md).

[User guide](user.md)
