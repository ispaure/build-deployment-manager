# Storage management

The headless `storage_inventory.py` and `storage_cleanup.py` modules support the
[Manage build storage workflow](../user/workflows.md#manage-build-storage).
They work without Qt or in-process project imports. The project bridge resolves
the registered checkout and invokes its adapter in the project interpreter.

## Scope and accounting

An inventory covers the selected registration. The sources are the adapter's
current `storage_inventory` rows and evidence entries from the registration's active and known results roots, plus optional
`test_evidence` folders. Old result roots retain their recorded paths. See the
[checkout folder layout](project-integration.md#checkout-folder-layout) for where
each kind of file belongs. Only explicit adapter cache
descriptions can classify an output as a rebuildable cache. All other adapter
outputs go in Builds and working files and retain their project descriptions.
Run holds refer to entries and contribute no allocation of their own. The
retirement history is a separate view of held and retired runs.

Normalize paths, merge exact aliases and keep their owners and references. For
nested entries, assign known child allocations to their categories and assign
the known remainder to the parent. Incomplete or inconsistent measurements
produce partial estimates. An unknown allocation stays unknown. A conflict in
ownership or protection is a reason to withhold a destructive action. An adapter
may allow a separately declared nested cache to be removed from a held parent.
The separate Available to review estimate uses non-overlapping eligible output
footprints and bulky evidence bytes. It excludes entire-run history deletion
and known protections, and never replaces a fresh cleanup preflight.

Inventory uses commonUtils `DirectoryCache` with a Build Manager database and
writer lock under `cache/` in the Manager's application-data folder. The database
is named `storage-index.sqlite3`. The Manager creates it when storage is first
measured, then reuses it across sessions. Scope scans to current inventory paths,
reuse covered descendants and reject linked ancestor chains. Discover candidates
from ownership declarations before indexing. A cached snapshot is a stale
estimate while the worker revalidates and refreshes. Close readers after use and
invalidate affected scopes after mutation.

After measuring storage, the worker uses the index's exact-root removal API to
drop saved scans for folders confirmed absent. Permission and I/O errors leave
saved scopes eligible for a later check. SQLite reuses small amounts of unused
space and compacts the database once the unused pages reach a quarter of the
file or 64 MiB. Compaction uses the index writer lock and retries on a later
measurement if a reader or writer is busy. Only the measurement index is edited.

Saved-run and test-evidence discovery already reads file metadata to calculate
bulky bytes. Reuse those measurements for evidence scopes with complete block
counts and matching directory identities. Mixed ownership scopes still share
one index scan for comparable parent and child totals. Cleanup previews and
execution recheck ownership and protections without loading the workflow list.

Size on disk reports estimated allocated file bytes. Track unknown allocation,
incompleteness and freshness separately from the byte count. Keep any adapter
size estimate distinct from indexed allocation. The keyboard-accessible list
and optional commonUtils treemap use the same disjoint category totals. A
bounded chart sample cannot supply the inventory total. Actual reclaimed space
depends on filesystem behavior, including compression, clones and hard links.

## Project disk space and shared locations

The headless `project_space.py` measures the **Disk space…** window. It reads
folders without following links and never deletes anything. `shared_locations`
lists what every project on the Mac shares. Each location is measured only:

- iOS simulators, from CoreSimulator's `Devices` folder
- Android emulators (`~/.android/avd`)
- Xcode DerivedData and iOS DeviceSupport
- `~/.gradle`
- the Manager's own `storage-index.sqlite3`

`simulator_space` reads each device's `device.plist` and the device set's
`device_set.plist`. It never runs simctl. It sorts devices into three groups:

- **Recorded by projects**: the UDID, or a pending record's name, is in the
  [simulator ledger](adapters.md#simulator-ownership-ledger).
- **Xcode default simulators**: the device is in `DefaultDevices`, or paired
  with one in `DevicePairs`.
- **Unowned simulators**: everything else. These are always listed in full,
  never folded into "other items".

If the ledger cannot be read, every non-default simulator shows as unowned and
the note says why. Each simulator's size is its whole device folder.
`data/Library/Caches/com.apple.containermanagerd/Dead` is a separate child
named **Dead app copies**, not counted twice. These copies are left behind when
an app is reinstalled. Group and simulator notes total them. The window's
summary line repeats the count and size of unowned simulators.

Opening a retained build (`app_launch`) unpacks or copies it into
`launches/<checksum prefix>/` under the Manager's cache folder
(`registry.cache_directory()`), never into a checkout or run folder. Each
launch reuses a verified copy and removes all but the five most recently
launched ones under `launches.lock`. A build installed into a simulator or
emulator then lives in that device, like any other installed app.

## Preview and deletion authority

A cleanup preview binds the selected project and inventory identities, intended
action and available filesystem version facts. The preview accounts for covered
descendants and aliases, identifies protected or ambiguous selections, and
explains what the action removes and preserves. Confirmation defaults to No.

After confirmation, a fresh preflight checks registration, scope, selected
entry identity and current protection before the manager delegates any eligible
entries to their owners. A reviewed folder keeps its identity while its device,
inode and type match: writes inside a cache change its size and modification
time, and remeasured sizes do not change what was confirmed, so neither skips
it. A replaced folder has a new inode and is skipped. A reviewed file must still
match its size and modification time.

- **Adapter storage** goes through the existing `delete_storage` group/name
  protocol. The project applies its ownership, locking, lease, pin and hold
  checks. API 1 has no preview-issued inode token in the adapter transaction.
  Fresh manager preflight and the adapter's live admission are separate checks.
  The existing direct API and CLI storage actions continue to use the adapter
  contract. The reviewed dialog has its own preview and preflight.
- **Evidence cleanup** goes through `test_storage.py`. It rechecks declaration,
  links, protection, applicable locks, record or file identity and reviewed size.
  Bulky-only cleanup preserves run records, structured reports and delivery
  receipts. Whole-run cleanup removes history records after bulky content.
- **Retirement** goes through `run_retirement.py`. It records that the run can
  no longer continue and releases only its holds. It preserves evidence and the
  original outcomes, including unknown deliveries.
- **Adoption** goes through the adapter's `enroll_storage` action and follows
  project policy.

Command projects can separately enroll scratch and opt into completed payload retention. The policy is verified against the exact saved run. See [command scratch retention](project-integration.md#command-scratch-retention).

The index and the chart supply measurements and presentation. The adapter and
evidence or retirement owners apply the live guards at the point of mutation.

## Bulk clean up

`bulk_cleanup.py` repeats the per-project reviews across registrations without
new authority. `analyze_all` opens each registration through the project bridge
and gathers its inventory. It keeps three non-overlapping selections: the
`recommended_caches` rows, every output row that `unavailable(row, 'outputs')`
allows, caches included, and every evidence row that `unavailable(row,
'bulky')` allows, sized by its bulky bytes. Build outputs are the difference
between the first two. `kept_space` totals each protected row not inside
another protected or selected one, grouped by `kept_label` into reasons a
person can act on, with `KEPT_ADVICE` for each. The analysis trusts a saved scan while each folder in it keeps its identity
(`gather(validate_files=False)`): that catches added, removed and renamed
entries without an `lstat` of every saved file, but not a file changed in
place, which the reviewed storage dialog still checks. It walks the checkout
for its size on a separate thread, beside the adapter and index work. The project size is the
measured checkout plus every inventoried location stored outside it, so the
after-cleanup figure never goes below zero. A registration that cannot be
resolved or read is recorded with its error, and analysis continues.
`clean_all` runs `prepare_preview` and `execute` for each analyzed project in
order: first the `bulky` action for run and test files, then the `outputs`
action with build outputs, or the `caches` action for caches only. Evidence
goes first because removing a stale command workspace retires the saved runs
that used it, which rewrites their records; their reviewed files would then
look changed and be skipped. Every removal keeps the owner's identity,
protection and lock checks. Regained space is the analyzed size of each
previewed folder that is gone afterward, plus the bulky bytes of each evidence
entry its owner removed. Cancellation drains the admitted removal and skips
later projects.

Each analysis also asks `xcode_derived_data.orphaned` for folders in Xcode's
shared DerivedData whose `info.plist` records a `WorkspacePath` inside the
checkout's `tmp/` that no longer exists and that have been idle for an hour.
Native builds in disposable trees leave these behind when they do not pass
`-derivedDataPath`, as CMake's Xcode generator and its try-compile probes do.
No build can reuse such a folder, and no project inventory sees it. The rows
count as rebuildable caches. `clean_project` removes them last through
`xcode_derived_data.remove`, which rechecks the recorded workspace and keeps
`info.plist` as ownership proof until the folder is gone. A folder without
readable metadata, a linked folder, or one whose project is outside `tmp/` or
still exists is never offered. Command projects also run
`xcode_derived_data.sweep` after each run's
[command scratch maintenance](project-integration.md#command-scratch-retention). A
workspace that cleanup removes is offered on the next analysis.

`older_builds` adds the rows a latest-only retention pass would act on: it asks
a project that supports `storage_retention` for a preview with `latest=True`,
which replaces the project's `keep`, `age_days` and `keep_completed` with
`command_storage.LATEST` (each operation's newest completed run) for that pass
only, and keeps every `compact`, `scratch` or `remove` row not already under a
selected output. They count as build outputs. `clean_project` applies the pass
after the build-file review, through the same receipt, lock and saved-run checks
as the sweep after a run, and counts each analyzed workspace it changed.

Every xctrace or Instruments recording writes an `instruments<random>.ktrace`
file into the per-user temporary folder (`DARWIN_USER_TEMP_DIR`, which `TMPDIR`
does not redirect) and keeps it after saving the `.trace` document, which reads
without it. A killed recording leaves one too, and one profiling session can
leave tens of gigabytes that belong to no project. After the projects,
`clean_all` runs `instruments_scratch.sweep`, which removes only regular,
unlinked files with that exact name, owned by the user and unchanged for 15
minutes, and nothing at all while an `xctrace` or `Instruments` process runs or
the process list cannot be read. It reports them under the `instruments-scratch`
results key, which the progress dialog shows as its own row. Command
maintenance runs the same sweep after each run. Profiling agents should save
`.trace` documents under the checkout's `tmp/evidence/<run-id>/`.

Every `devicectl device install app` also stashes a full copy of the app in
CoreDevice's own container, under
`~/Library/Containers/com.apple.CoreDevice.CoreDeviceService/Data/Library/Caches/AppInstallationBinaryDeltas/<bundle id>/<build hash>/<device id>/`,
so a later install to that device can send only the difference. Only the newest
copy per app and device can serve as that base, and CoreDevice never removes the
others. `coredevice_deltas.sweep` keeps the newest copy of each app on each
device and removes the rest once they have been idle for 15 minutes, and nothing
while a `devicectl` process runs or the process list cannot be read. A removed
copy costs at most one full install instead of a delta. `clean_all` runs it
after the Instruments sweep under the `coredevice-copies` results key, and
`device_install` runs it for the installed app after each verified CoreDevice
install, where a failure never fails the install. macOS keeps other apps'
containers private: without Full Disk Access for the app that started the
Manager, the sweep reports that it is blocked and removes nothing.
`python -m build_manager.coredevice_deltas` lists the copies it would remove;
`--apply` removes them.

After the projects, `analyze_simulators` sizes each device in
CoreSimulator's default set with its owner from the
[simulator ledger](adapters.md#simulator-ownership-ledger), its dead app copies and its
installed apps. It reads plists, folders and the process list, since
`device.plist` does not keep a running device's state current; it never runs
`simctl`, erases or deletes. `simulator_call` turns each row into advice, and
`notable_simulators` leaves out Xcode defaults under `NOTABLE_BYTES` that are
not booted. `bulk_cleanup_ui.py` hosts the analysis and progress windows as
non-modal Manager tool windows; a failed simulator measurement is reported in
its section and never hides the project analysis.

## Request lifecycle

The storage window is not modal: one window per project stays open beside the
Manager, and opening it again brings that window forward. Confirmations are
sheets on that window. The dialog presents scope and loading first. Inventory, index work and preflight
run off the Qt thread. Results belong to a request generation so that a stale
result or error cannot overwrite the current view. Read cancellation is
cooperative. During deletion, cancellation stops between selected entries and
allows the admitted operation to finish. Closing waits for that work to drain.
The cleanup result records completed, skipped and failed entries and stays in
the window's status line rather than another popup. Quitting the Manager waits
for a storage window that agreed to stop after its current removal. Refresh
ownership and evidence after invalidating affected measurements and before
allowing further destructive actions.

[Developer guide](development.md)
