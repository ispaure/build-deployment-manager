# Manager configuration files

Open **Manager settings… → Open configuration folder** to find the active
registry, including one selected with `--registry`. The default application
data folder is `~/Library/Application Support/BuildDeploymentManager` on macOS,
`%APPDATA%/BuildDeploymentManager` on Windows, and
`${XDG_CONFIG_HOME:-~/.config}/BuildDeploymentManager` on Linux.

| Path under application data | What it stores |
| --- | --- |
| `configuration/devices/ios.ini`, `configuration/devices/android.ini` | Shared device IDs, labels and whether each device opens the app after an install. |
| `configuration/projects/<name>/registration.json` | Checkout path, last run choices and the project's presets. |
| `configuration/projects/<name>/profile.json` | Per-checkout adapter settings where supported. |
| `configuration/projects/index.json` | Stable registration IDs and current selection. |
| `configuration/shared-settings.json` | Named account references, project bindings and machine settings. |
| `appearance.json` | Manager text size. |
| `simulators/ledger.json` | Simulators projects created or adopted through the Manager, under the host's default application data folder. The disk-space view uses it to find unowned simulators. |
| `resources/scheduler.json` | How many jobs of each work class may run at once on this computer, for every project; see below. |
| `resources/test-workers.json` | Local worker ceilings under the host's default application data folder, shared even with other registries. |

Use **Project settings…** for validated project edits. Use **Manager settings…
→ Accounts** to create a named credential reference; projects pick it by name
from each key field's dropdown. `configuration/shared-settings.json` keeps these
accounts and the shared test machines. A
GitHub reference can use an existing helper or the name of an environment
variable. Bindings use the project's descriptor ID and can be shared across its
worktrees. Keep credential values and private files in protected storage.

## Add or rename a shared device

Edit the platform INI. Under a single `[devices]` section, enter one
case-sensitive ID and display label per line.

```ini
[devices]
LabPhone42 = Build lab phone
LabTablet84 = QA tablet

[open after install]
LabPhone42 = no
LabTablet84 = yes
```

The optional `[open after install]` section says, per device, whether the app
opens once Build Manager has installed and verified it. A device missing from
it stays closed, and **Settings › Devices** writes an explicit `yes` or `no`
for every device (new devices start at `no`); **Open after install…** switches
the selected device. `no` is also a standing rule for people and agents working
by hand: leave the app closed on that device, and read nothing from it, unless
the owner asks for that specific device. If opening fails (a locked phone), the
install still counts and the step says why.

Use the hardware serial for Logistics on Android and the UDID for iOS.
Save and choose **Reload** in the recipient picker. When the project also lists
that ID, the catalog label takes precedence. **Add ID** adds a recipient to the
current selection. To share it across projects, add it to the INI. Deleting a
catalog entry can leave references in old presets or project choices.
See [Logistics devices](logistics.md#install-on-selected-devices) for connection
overrides and pairing requirements.

## Limit parallel test workers

Use **Manager settings…** to set ceilings per platform and across this computer.
Plans that participate reserve from both ceilings, including other Manager runs.
Some project tests use one worker. Compiler, emulator and external-tool
concurrency follows its own policy. After changing limits, prepare a fresh plan
so the review shows the current reservations.

## Limit heavy work across projects

`resources/scheduler.json` sets how many jobs of each work class run at once
on this computer, across every project and `build-manager slot` job. List only
the classes you change; the others keep defaults sized from the core count:
one `compile` job (two on 16 or more cores), `metal-check` at a quarter of the
cores (2–4), `test` and `io` at a quarter of the cores (2–8), two `simulator`
and two `device`.

```json
{ "capacities": { "compile": 1, "metal-check": 2 } }
```

A change applies to the next job that queues; jobs holding slots keep them.

Admission to the heavy classes, `compile`, `metal-check` and `test` by default,
also follows the load. Once the one-minute load reaches 1.25 per core, or
macOS reports memory pressure, a heavy class admits only one job, until the
load falls back to 0.75 per core. At 0.35 per core or less, it admits one more
than its capacity. The two busy thresholds keep admission from flapping. Running
jobs are never stopped; only new ones wait. A step or slot job that starts
while busy also caps its own parallel tools at `busy_jobs`, by default a
quarter of the cores (at least two); see
[work classes](../development/project-integration.md#work-classes). Change any
of these under `admission`:

```json
{ "admission": { "heavy": ["compile", "metal-check", "test"], "busy_load_per_core": 1.25,
                 "calm_load_per_core": 0.75, "quiet_load_per_core": 0.35,
                 "quiet_extra": 1, "memory_pressure": true, "busy_jobs": 0, "min_free_gb": 100 } }
```

`min_free_gb` is the free-space floor before a command project copies its
checkout into a new workspace (0 turns it off). When the volume that holds the
project's runs has less free space, the Manager first applies storage retention:
this project, then the other registered command projects whose runs share the
volume. It removes only what retention would remove after a run, and never a
workspace that an open, held or unreadable run needs. If the volume is still
under the floor, the plan is refused and the message says what was tried. To see
what retention would remove from one project, without changing anything, run
`build-manager storage --project NAME --retention`. Add `--apply --confirm` to
apply it. Add `--latest` to keep only each operation's newest completed run
instead of the count and age the project declares.

Waiting jobs say why, for example `2 running, 1 allowed now`. Every process
shares one load reading, taken at most every 5 seconds and kept in
`resources/scheduler-state.json`.

### Wait in line

Jobs waiting for a work class take freed slots in rank order, not whichever
asks first. A job's rank is its priority (`low`, `normal` or `high`), plus one
for every 10 minutes it has waited, so a low-priority job still gets its turn,
minus one for every slot of that class its project already holds, so one
project can't take every slot while another waits. Ties go to the job that
started waiting first. A waiting job says how many are ahead, for example
`1 ahead in line`. Change the aging or turn off the fair share under `queue`:

```json
{ "queue": { "aging_minutes": 10, "fair_share": true } }
```

A project sets its priority with `"priority": "low"` in `build-project.json`;
`build-manager slot --priority` sets a slot job's. A project can also hold
fewer slots of a class than the machine allows, with `work_limits` (see
[work classes](../development/project-integration.md#work-classes)); machine
capacities are the ceiling every project shares.

### Shut down idle simulators

The Manager shuts down booted simulators that nothing has used for a while, so
they don't pile up. Something is using a simulator while a lease holds it, or
while a host program names its UDID: `xcodebuild`, `simctl`, `lldb`, `idb`,
Appium, Maestro, Detox, fastlane or `xctrace`. A `simctl spawn` counts only
while it's younger than the timeout, so a forgotten `notifyutil -w` doesn't
keep a device up for days. A simulator nothing uses is shut down once it has
been idle for its kind's timeout:

| Kind | Idle minutes |
| --- | --- |
| Shared-pool simulators that `simulator lease` lends | 10 (`shared_minutes`) |
| Simulators a project recorded | 30 (`recorded_minutes`) |
| Unowned and Xcode-default simulators | 60 (`unowned_minutes`), and never while Simulator.app is open |

Each shutdown is logged with its reason in `resources/reaper.log`. A pass runs
when a run or a `slot` job starts, at most every 5 minutes, and whenever you
run `build-manager reap`. Change the timeouts, list simulators to leave alone
by UDID or name, turn on dry-run or turn reaping off under `reaper`:

```json
{ "reaper": { "shared_minutes": 10, "recorded_minutes": 30, "unowned_minutes": 60,
              "vm_minutes": 30, "never": ["Demo iPad"], "dry_run": false, "enabled": true } }
```

The reaper's idle clock starts at the first pass that finds a simulator idle,
so a device booted long before any pass gets its full timeout. Android
emulators aren't reaped yet.

The same passes shut down the Manager's own VMs: the Linux and Windows test
machines and the macOS build machine that this checkout's `VM/` folder records.
No other guest is touched. A VM is in use while:
- Manager code works in it, such as a guest workload or a macOS build machine
  command;
- a host process works with it: any process naming its UUID, such as `prlctl`
  or a project's own VM backend, or `ssh`, `rsync` or `scp` to the build
  machine. The VM's own Parallels process names its UUID too, for as long as the
  VM runs, so it doesn't count, and neither does a `prlctl stop`;
- it's being set up, started or stopped.

A VM nothing uses is shut down once it has been idle for `vm_minutes` (30). Idle
time counts from the later of its last use and the first pass that saw it
running. The shutdown is the clean one described in
[virtual machines](virtual-machines.md): it never forces a guest off or discards
saved state. A VM you start yourself (**Start**, or the `start` command) stays
running until the Manager next uses it. Add a VM's name or kind (`linux`,
`windows`, `macos`) to `never` to keep it up. `build-manager queue` lists each
running Manager VM under `vms`, with why it's kept or that it's due.

## Back up and recover

Close the Manager before backing up or editing JSON. Copy `configuration/`
and retain any earlier `projects/` data.

`configuration/` is the part to keep: projects, presets, devices, accounts and
test machines. It can be a symlink to a synced or backed-up folder: close the
Manager, move the folder, and link its old path to it. The Manager writes it
atomically through the link. Run only one Manager at a time against a synced
copy, or the sync service makes conflicting copies. Registrations keep each
checkout's full path, so on another computer use **Locate moved checkout…** if
the path differs. The rest of the data folder rebuilds or belongs to this
computer: `cache/` and `test-evidence/` are caches, and `resources/`,
`simulators/`, `diagnostics/` and `locks/` hold this computer's state. Keep
`credentials/` in private, encrypted storage, never in a plain synced folder. Keep registration IDs and field types
when restoring. Prefer **Locate moved checkout…** for a path change. If a hand
edit causes an error, restore the backup before restarting.

Earlier `registry.json` and `settings.json` files are pre-migration snapshots
when the active configuration tree exists. Use one Manager version per data
folder. See [migration details](../development/migration.md) for rollback.

[User guide](user.md)
