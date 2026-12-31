# Project integration and guest workloads

Use a command project for local test/build commands and their declared
settings; use an API-1 adapter for custom source capture, selectable suites,
native builders or release policy. Both feed the existing Plan/Phase executor and retain normal review,
logs, artifacts and failure behavior. Neither path discovers or executes tests
merely because their files exist.

## Command projects

A project can contain just `build-project.json`, without a Python bridge or
project Python environment. Executables still need their own installed dependencies.
The command descriptor uses schema 1 / adapter API 1 with `name`, `project_id`
and this catalog:

```json
{
  "schema": 1,
  "adapter_api": 1,
  "project_id": "org.example.widget",
  "name": "Widget",
  "commands": {
    "source": ["package.json", "package-lock.json", "src"],
    "operations": {
      "Build": [{
        "id": "build",
        "argv": ["npm", "run", "build", "--", "--outDir", "{output}"],
        "effect": "build",
        "timeout": 600
      }]
    }
  }
}
```

For a scaffold, run the following from the Manager environment. The command
creates a descriptor exclusively, then you must fill in `commands.source`
with public inputs before preparing a plan. The scaffold declares
`"results": "tmp/build-manager/runs"`, the
[checkout folder layout](#checkout-folder-layout); add `/tmp/` to the project's
`.gitignore`.

```sh
build-manager init-project /path/to/project --name Widget --project-id org.example.widget --command npm run build
```

The example above assumes the project's build script accepts `--outDir`; it does not
install npm packages. Declare dependency preparation as an earlier command when
needed. Dependencies must remain isolated to the captured project workspace.

The catalog derives `host` / `Local` capabilities and operation names. Do not
maintain a second capability list. Commands are argument arrays, never shell
strings. Each step has an ID and explicit `test`, `build`, `inspect` or `maintain`
effect. Use `maintain` for a step that updates the project's own checkout files,
such as regenerating game files or a cache; review and History show it as
**Update local files**.
`commands.excluded` optionally lists tracked files a capture leaves out on
purpose, such as `docs` or `*.md`: a path covers a folder's contents, and
wildcards match whole paths. `commands.project_inputs` lists tracked files
steps read from the live checkout through `{project}`, and `layout.upstream` an
upstream codebase kept as it is; neither is captured. `check-project` warns
about tracked files outside all of these. `build-project.json` and Git's own
`.git*` files count as excluded without being listed. A capture holds them only
when `commands.source` lists them, never `.git` itself, and no step should need
them, so tests in a run shouldn't depend on them. `check-project` also compares
the checkout with the [project layout](project-layout.md).
Optional step fields are `cwd` (relative to captured source), `dependencies`,
`environment`, `timeout`, `artifacts` and `artifact_types`. Artifact paths are
relative to the generated artifacts directory; `junit` reports provide test cases.
Commands must create their declared outputs. Dependencies name preceding steps.

`{source}`, `{output}` and `{project}` are literal substitutions inside arguments
and environment values. `{project}` allows an explicit project interpreter path,
for example `{project}/.venv/bin/python`; commands should read application inputs
from `{source}`. This is trusted executable configuration, not a sandbox.
`{manager_python}` and `{manager}` are the Manager's own interpreter and source
root, for steps that call its helpers with `"PYTHONPATH": "{manager}"`, such as
[builds with an older Xcode](#builds-with-an-older-xcode).

### Builds with an older Xcode

An app that must run on iOS 12 to 16 needs Xcode 15.4, which only runs in the Manager's
macOS build machine ([setup](../user/legacy-ios.md)). Declare one Build operation whose
command step calls `mac_guest build-ios`. It copies `--source` into the guest and builds
`--scheme` there, unsigned, for iOS devices. Then it signs the app on the host with the
project's Apple signing settings (the step receives them in `BUILD_MANAGER_SETTINGS`),
checks it, and writes the facts it checked as JSON:

```json
{"id": "build-ios-12", "argv": ["{manager_python}", "-B", "-m", "build_manager.mac_guest", "build-ios",
  "--source", "{source}", "--project", "App/App.xcodeproj", "--scheme", "App",
  "--output", "{output}/App.zip", "--minimum-ios", "12.0", "--bundle-id", "com.example.app",
  "--info", "{output}/build-info.json"],
 "env": {"PYTHONPATH": "{manager}"}, "timeout": 5400,
 "artifacts": ["App.zip", "build-info.json"]}
```

- `--project` is the `.xcodeproj` or `.xcworkspace`, relative to `--source`. Xcode 15.4
  opens projects up to format 56 (Xcode 14), so a project that uses folder-synchronized
  groups (format 77) needs its own older project file.
- `--configuration` defaults to Release. `--cache` names the guest's derived data and
  defaults to the scheme. One source folder per cache keeps later builds incremental, and
  builds of one cache take turns.
- The build fails unless the app has `--bundle-id`, asks for exactly `--minimum-ios`, is
  built for arm64 and passes `codesign --verify`. Arguments after `--` go to xcodebuild;
  signing and derived-data arguments are refused.
- A project that must prepare its source first, such as converting pictures, runs its own
  script that prepares a folder and calls `build-ios` on it.
- Deliver the zip to the **iPhone / iPad** destination (`ios-device`) as usual. Devices on
  iOS 16 and earlier are reached over USB (`legacy_ios`), and `legacy_ios push` copies
  files into the app's Documents.

`mac_guest build` is the lower-level step behind it. It builds any xcodebuild arguments
in the guest and returns one product from the derived data.

Only declared ordinary source files/directories are copied. In a Git checkout,
files Git ignores inside them are skipped, so a hand-run build left in a listed
folder never enters a capture. Set `"include_ignored": true` in `commands` for a
project that really needs ignored inputs; `check-project` then warns when that
copies 50 MB or more, and it always lists ignored content under
`commands.source` in `ignored_under_source`. Ignored files inside submodules
are still copied. Links, traversal,
`.git`, `.venv`, `__pycache__` and `test-results` inside those inputs are rejected.
Do not select the entire repository with `.`. Captured bytes are hashed and later
working-tree edits do not change the copy. Command changes enter source identity.
Preparation stores fresh copies under the project's results directory. The
project can declare automatic retention for generated working directories.
Use custom adapters for production snapshot and release policy.
Historical revisions and focused patterns are intentionally rejected rather than
silently ignored. Deliver through a declared
[delivery journey](#command-delivery-journeys). To run `build-tests.json`
suites with results, suite selection and gates in front of chosen operations,
declare a [Manager test route](test-manifests.md#manager-test-route) with the
project's interpreters, such as `{project}/.venv/bin/python`.

### Command settings

Add an optional top-level `settings` object to show a project's configuration
in **Project settings**, such as its Firebase, TestFlight and Google Play
destinations. Each name is `section.field`. Its value is the default kept in
the repository, either as a plain value or as an object:

```json
{
  "settings": {
    "firebase.group": "friends",
    "google_play.package_name": {"value": "org.example.widget", "read_only": true},
    "google_play.track": {"value": "internal", "choices": ["internal", "alpha"]},
    "auth.google_play_reference": {"value": "~/Library/Application Support/BuildDeploymentManager/credentials/google-play/service-account.json", "kind": "reference"}
  }
}
```

Object fields are `value` (text, whole number or true/false), `label`,
`description`, `read_only`, `choices` and `kind` (`text`, `multiline`,
`reference` or `directory`, for text values). Prefixes such as `firebase`,
`testflight`, `google_play` and `github` place fields on that provider's
Delivery page, including run fields: a preset or run overrides them in Choose work.
`auth` account choices go on their provider's page, first (`ACCOUNT_CHOICES` in
`settings_ui.py`); other `auth` fields go under Account references. Fields
`firebase.group` and `testflight.external_group` (or a field declaring
`"shared": "accounts:<provider>:groups"`) are dropdowns of the account's
tester groups. Choosing an account can also fill companion fields from it
(`SHARED_COMPANIONS`): `auth.github_kind` follows the GitHub account chosen in
`auth.github_reference` and is not shown. A field may also declare `"page": ["Environments & tools", "Windows"]` (an
intent and a page name), `"group"` (a sub-heading shared by consecutive fields)
and a numeric `"order"`; pages with ordered fields follow their earliest field.
`"placeholder"` says what a blank value means, such as "Automatic". A row with
`"display": "run"` is a per-run preview: it is left out of Project settings and
shown beside Choose work's build number override; `"display": "hidden"` omits a
row another one already explains. A field with `"section": "Legacy"` goes under Advanced → Legacy,
for compatibility fields that live pages should not show. A `reference`
shows whether its file exists. Defaults never hold secrets: point at a
protected file instead.

Saved edits go to the project's private `profile.json` beside its registration,
outside the checkout. Saving a default or resetting a field removes its
override. Each prepared step receives the effective values as a JSON object in
`BUILD_MANAGER_SETTINGS`, and the plan records their hash. Scripts that also run
outside the manager can read the same defaults from `build-project.json` and the
overrides from that profile.

### Command delivery journeys

Add a top-level `journey` to deliver what declared operations build. Each
destination names a Manager `provider`, the `build` operation and the
`artifact` it delivers; the project keeps its build commands, signing and
destination settings:

```json
{
  "journey": {
    "provider_interpreter": "{project}/.venv/bin/python",
    "destinations": {
      "ios-devices": {"provider": "ios-device", "build": "Build iOS Development App", "artifact": "app-device.zip"},
      "android-devices": {"provider": "android-device", "build": "Build Firebase APK", "artifact": "app.apk"},
      "firebase": {"provider": "firebase", "build": "Build Firebase APK", "artifact": "app.apk"},
      "google-play": {"provider": "google-play", "build": "Build Google Play Bundle", "artifact": "app.aab"},
      "testflight": {"provider": "testflight", "build": "Build TestFlight IPA", "artifact": "app.ipa"}
    }
  }
}
```

A journey needs a [test route](test-manifests.md#manager-test-route): it becomes
the `host` platform, and Firebase, Google Play and TestFlight require it. Device
destinations may run without tests. The Manager derives the run fields: device
pickers (`devices.ios`, `devices.android`) filled from the shared device catalog,
and per-run tester notes (`firebase.release_notes`, `google_play.release_notes`,
`testflight.what_to_test`). One plan captures the source once, runs the test
gates, runs each selected build operation once and then the provider steps:

| Provider | Step | Project settings it reads |
| --- | --- | --- |
| `ios-device` | `build_manager.device_install`: checks the profile covers the device, installs, reads the app back | `testflight.bundle_id` (or `bundle_id` on the destination) |
| `android-device` | `build_manager.device_install`: USB or paired wireless debugging, `adb install -r` | `firebase.package_name` or `google_play.package_name` |
| `firebase` | pinned CLI from `build_manager.firebase_tools`, then `build_manager.firebase distribute` | `firebase.app_id`, `firebase.group`, `firebase.project_id` |
| `google-play` | `build_manager.google_play upload` | `google_play.package_name`, `google_play.track`, `auth.google_play_reference` |
| `testflight` | `build_manager.testflight deliver` uploads once, waits for processing and assigns to the configured groups | `testflight.app_id`, `testflight.bundle_id`, `testflight.group_id`, optional `testflight.internal_group`, `auth.testflight_reference` |

Declare `auth.testflight_reference` with `"value": ""` and `"kind": "reference"`,
so that no key path or team ID is in the project. Unless the project saves its own
choice, the field then gets the stored App Store Connect key of the project's Apple
team (`apple.team`), or else of the general Apple signing team:
`credentials/app-store-connect/<team>/testflight-auth.json` in the Manager's
configuration folder. Project settings shows the team it came from.

Declare `testflight.internal_group` under `settings` to show it in Project
settings → Delivery → TestFlight. Use the exact name of an existing internal
group for this app. The delivery plan lists both groups when configured.

Uploads run with `provider_interpreter` and the Manager source on `PYTHONPATH`;
that environment needs `cryptography` for App Store Connect and Google Play.
Build steps receive `BUILD_MANAGER_IOS_DEVICES` or `BUILD_MANAGER_ANDROID_DEVICES`,
a JSON list of the selected recipients, so signing can cover each of them. Every
install and upload records an attempt first; an interrupted one must be
reconciled, never repeated. Builds own version numbers: TestFlight refuses a
build number App Store Connect already has.

### Command scratch retention

Add an optional top-level `command_storage` object to `build-project.json`.
The following example covers two operations whose commands create native build
trees and a third whose tests create a disposable work directory.

```json
{
  "command_storage": {
    "generated": {
      "Build Android Probe": ["source/build/catcade"],
      "Build iOS Development App": ["mobile-project-*"],
      "Test": ["test-work"]
    },
    "keep": 3,
    "age_days": 1
  }
}
```

Generated folder names may start with a dot, such as Gradle's `source/android/.gradle`
or CMake's `source/android/app/.cxx`, but never reach into `.git`. A capture
that already contains any operation's generated path is refused with the paths
it found, since that scratch would otherwise be copied into every workspace.

Use the exact names from `commands.operations`, or the test route's
operation (`Test` unless `test_route.operation` names another). `generated`
is optional: a project that only runs its tests can declare limits alone,
such as `{"keep_completed": 2}`, and its run workspaces are still retired.
Each path starts at the
prepared workspace, where `source/` contains captured inputs and `artifacts/`
contains declared products. A trailing `*` on a literal final name prefix
matches immediate children, as with `mkdtemp(prefix="mobile-project-")`.
Declare only directories the command creates for disposable work. Preparation
checks they are absent from the fresh capture. The source root and the entire
artifact directory are reserved. Keep products under `{output}` and declare
each required package or test report in the step's `artifacts`. Project code
that writes from outside its command must coordinate through the workspace or
generated directory retention lease.

After changing the descriptor, reopen the project and prepare a fresh plan.
Storage actions do not require `trust` again. CLI `start`, `run` and `resume` invoke
`run_storage_maintenance` after executor leases are released. An explicit
`--output` can be elsewhere in the same checkout. Manager records that exact
run path and directory identity in a private receipt beside the workspace.
The receipt binds the prepared plan and the generated directory identities.
An eligible sweep verifies the exact saved plan, a passed result for every
step, the original artifacts and their hashed retained copies. It acquires the
supervisor, workspace, and retention locks before removing generated trees.

A delivery journey workspace enrolls the declared directories of each build
operation it ran, named by its destinations, and counts as its own operation.
Its install and upload receipts in `receipts/` are run evidence, like test-route
reports, and do not block retention. When a `deploy` step that names
`--device ID --receipt PATH` passes and its receipt says `"status": "installed"`,
the executor copies that receipt into the run folder's `device-installs/`, so
the **Devices** tab keeps the record after retention removes the workspace.
A receipt with no `status` at all counts too when it names the same `device`
and the app (`bundleIdentifier` or `bundle_id`, `packageName` or `package_name`);
any other status, or another device, does not. For a run without that copy, the
tab reads the prepared receipt, then the run's own `artifacts/` copy of it when
the step declared the receipt as an artifact. Project install helpers get the
same record by following that convention and writing `"status": "installed"`,
`package_sha256`, the app identifier, its version and its build. The tab reads
the identity read back from the device under `installed` or `installed_identity`
first, then top-level keys; the build may be `bundleVersion`, `versionCode`,
`build_number` or `build`.
The **Devices** tab uses the saved plan's `source.files_sha256` map to compare
captured files for different packages of the same app and platform. Command
projects already record this map. An adapter can supply it as project-relative
paths mapped to lowercase SHA-256 digests for the source used by the delivered
package. A retained delivery can carry the original package's source map.

The default policy keeps three completed workspaces with enrolled scratch per
operation and requires at least one day since last use. Within that day it
keeps at most twice the count, since a busy day can make dozens. The
triggering run is always kept. Pins, active leases, workflow holds, foreign runs, changed
directory identities and missing package evidence protect the workspace. A
retained package with a bulky suffix that is gone from the saved run, as **Remove
bulky files…** leaves it, is not missing evidence; a package that is still
present, or the workspace original while it remains, must match its recorded
digest. Linked cleanup roots and redirects to outside directories also block
removal. A broken link inside an owned tree is unlinked on macOS and Linux and
blocks removal on Windows, which cannot tell a broken directory link apart. Within an owned tree, file symlinks such as Gradle's generated
Python interpreter links can be unlinked. The target file retains its contents,
permissions and modification time. A later policy can prune previously enrolled
paths only within its current declarations. The inventory action is
read-only. Inspect the per-run `storage-maintenance.json` for removed paths and
protected candidates skipped during the sweep. Each sweep also removes Xcode
DerivedData whose recorded project in this checkout's `tmp/` no longer exists
and that has been idle for an hour. Native builds in a workspace leave this data
in Xcode's shared cache unless they pass `-derivedDataPath`.

A declared path that crosses a link resolving back inside the same workspace,
such as `source/build -> tmp/build`, is project layout. It is never followed or
removed, and only its destination's own declaration can enroll that folder. A
link that leaves the workspace still protects the whole workspace.

Receipts record each directory as a device and inode pair at its recorded path.
macOS can renumber a volume's device across restarts, so a matching inode at
the recorded path still identifies the directory. A replaced directory has a
new inode and stays protected.

#### Unfinished and receiptless workspaces

Some workspaces never enroll: a plan prepared but never run, a failed or
cancelled run, or a workspace prepared before the project declared
`command_storage` and so without a receipt. The storage maintenance after each
run removes a due one as a whole, and so can the reviewed storage dialog, Bulk
clean up and `storage --delete`, named by its `prepared-…` folder. Such a
workspace is due only when:

- it is beyond the newest `keep` unfinished workspaces of its operation
  (receiptless workspaces count as one group), or idle for more than three
  days, when the count no longer keeps it;
- its last activity is older than `age_days`, and never less than one day, since
  a prepared plan may still be waiting in Review plan, unless every saved run
  that used it has ended (failed, cancelled or retired, none held): the count then
  keeps the newest for a resume, and the grace no longer applies;
- no saved run in the project's run folders that uses it is queued, running,
  awaiting review or of unknown outcome, holds it or cannot be read;
- it has no active workflow hold, `.keep` pin or operation or retention lock.

Removal takes the operation and retention locks and rechecks all of the above,
plus the tree checks for mounts, redirected directories, nested checkouts and
Manager runs. The inventory applies the same tree checks, so it never offers a
workspace that removal would refuse. A nested `.git` directory below the
workspace or generated root, such as a dependency clone a build patched in
place, passes when every commit in it is on its remote, as described for
[test evidence](adapters.md#test-evidence-folders). A pin made with `git init`,
`git fetch --depth 1 URL REV` and a detached checkout has no remote; it passes
when `FETCH_HEAD` shows every commit it holds was fetched from a network URL.
A directory link inside a generated root may point anywhere in the same
workspace on POSIX, where removal unlinks the link and never follows it; a link
that leaves the workspace keeps the scratch. Removal then retires each
failed or cancelled saved run that used the workspace, because it can no longer
continue, and removes the workspace and its receipt. A saved run written with `--output` outside the project's run folders
is not found, so its workspace relies on the age and count rules alone.

The reviewed storage dialog and the confirmed `storage --delete` command can remove
eligible command scratch. The owner checks the saved run, artifacts and leases
again before removing the reviewed directories.

On APFS the run folder's copy of each artifact is a clone of the original, so a
retained package does not take its size twice. Storage review still reports both.

Set `keep_completed` to retain only the latest successful command payloads per
operation. Older runs keep their plans, reports and logs. Their captured
sources and original and copied packages are removed, and their runs are
retired from continuation. `max_completed_bytes` optionally reduces payload
retention further under disk pressure. The newest successful run for each
operation, pins, active leases and pending workflows take precedence over the
budget. The budget covers enrolled command payloads in the current results
location and does not govern ad hoc files or other results folders.
Compaction runs in the storage maintenance after each successful run, and
it records the payloads of runs completed before `keep_completed` was set
when it first reaches them, so turning the setting on also compacts those.
It compares each artifact folder, subfolders included, with the saved run's
inventory: a package in `artifacts/development/` is expected, while a file no
phase recorded keeps the payload. The Manager's own hold record beside an
expected entry, such as `.development.manager-holds.json` left by a device
install, does not count once its hold has ended; a live hold still protects. A generated folder that the descriptor
declared only after a run enrolled is left in place and does not keep the
enrolled folders; a recorded folder that was replaced since still does.

`build-manager storage --project NAME --retention` previews what retention
would do now, with no run triggering it, one row per workspace: `compact`,
`scratch`, `remove`, or `keep` with the reason. The sizes are allocated bytes,
so APFS clones that share blocks count more than once. `--apply --confirm`
applies the same rules. `--latest` narrows that pass to each operation's newest
completed run, whatever `keep`, `age_days` and `keep_completed` say; an
unfinished preparation still gets its grace period, and the descriptor's limits
still govern the sweep after each run. **Bulk clean up…** offers the same pass. The [free-space floor](../user/configuration-files.md#limit-heavy-work-across-projects)
applies them across command projects before a capture when the volume is short
of space.

Each prepared workspace has a receipt binding it to its plan identity. The GUI
and `--authorize-deliveries` rewrite a plan as it starts (the start-review
policy, and authorizing deliveries at start). The receipt therefore also lists
those `started_identities`, and maintenance accepts the run under any of them.
For receipts written before that list existed, maintenance accepts the plan
only if undoing those rewrites gives a plan whose SHA-256 equals the recorded
identity.

### Command project caches

A cache that operations build inside the checkout itself, outside the prepared
workspace, such as an engine's import cache under `tmp/build`, is invisible to
storage review unless the project declares it. Add a top-level `command_caches`
object to `build-project.json`:

```json
{
  "command_caches": {
    "paths": ["tmp/build/Library", "tmp/build/toolchains/*"],
    "keep": ["tmp/build/toolchains/current-*"],
    "operations": ["Build", "Update Game Files", "Clean"]
  }
}
```

- `paths` are checkout-relative. Only the last component may use `*` or `?`,
  and each match is one entry, removed whole. Paths may not overlap captured
  source, the results folder or `.git`.
- `keep` patterns name entries that stay, such as the toolchain in use. An entry
  that a pattern matches, or that could contain a match, is listed but protected.
- **Clean up caches…**, **Bulk clean up** and `build-manager storage --delete
  'Project caches=NAME' --confirm` list and remove the other entries. This
  works with or without `command_storage`.

### Pinned host tools

A project whose steps run the Manager's pinned Node or Rust lists them in
`build-project.json` as `"host_tools": ["rust"]`. Each run installs a missing or
newly pinned one before its steps, verified against its pinned checksum; see
[adapters](adapters.md) for what each tool provides.

`host_tools` can also name tools a project uses from this Mac's PATH:
`ccache`, `cmake`, `ninja`, `pkg-config` and `ffmpeg`. The Manager doesn't
install these. Before each step it checks that they start, and fails the step
early with the fix when one doesn't, for example `Homebrew ffmpeg is broken:
missing libjxl.0.11.dylib; run `brew upgrade ffmpeg``. That happens when a
Homebrew upgrade replaced a library the tool was built against. A broken
`ccache` is bypassed instead of failing the step. Every step runs with
`HOMEBREW_NO_AUTO_UPDATE=1` and `HOMEBREW_NO_INSTALL_UPGRADE=1`, so a
`brew install` inside a step never upgrades formulae that other tools share.

### Work classes

Each step queues for a host-wide slot of its work class, shared with every
run, project and `build-manager slot` job. Most projects declare nothing: the
first of these that gives a class wins.

1. The step's own `work_class`, set by its adapter.
2. The project's `work_classes` in `build-project.json`, step ID patterns where
   the first match wins:

   ```json
   { "work_classes": { "check-host-*": "metal-check", "link-*": "none" } }
   ```

3. The Manager's step ID defaults (`scheduler.DEFAULT_PATTERNS`), in order:

   | Step IDs | Class |
   | --- | --- |
   | `build-*`, `*-build`, `compile-*` | `compile` |
   | `upload-*`, `firebase-*`, `sign-*`, `package-*`, `verify-*` | `io` |
   | `*simulator*`, `*-sim-*`, `ui-*` | `simulator` |
   | `install-*`, `ready-*`, `*device*` | `device` |
   | `test`, `tests`, `test-*`, `tests-*`, `*-test`, `*-tests`, `unit-*`, `validate`, `validate-*`, `validation`, `*-validation`, `lint`, `lint-*`, `*-lint` | `test` |

   Earlier rows win, so `ui-tests` queues for a simulator and `test-device`
   for a device.

4. The step's command: `xcodebuild`, `ninja`, `make`, `cargo`, Gradle,
   `cmake --build` or `swift build` is `compile`; `pytest`, `tox`, `nox`,
   `swift test` or `python -m pytest`, `unittest` or `build_manager.contracts`
   is `test`; `simctl` is `simulator`; and `devicectl`, `ios-deploy` or
   `adb install` is `device`.
5. A step whose own `effect` is `test`, such as each suite of a
   [test manifest](test-manifests.md), is `test`. A step that only inherits its
   plan's effect isn't.

Anything else does not queue. Neither does a step whose `kind` is `cleanup`,
whatever its class: it frees what its run still holds, such as a simulator.
Waiting steps take freed slots in rank order: a project can declare
`"priority": "low"` or `"high"` (default `normal`) in `build-project.json`,
and a `build-manager slot` job a step starts waits at that step's priority. See
[wait in line](../user/configuration-files.md#wait-in-line).

A project can also hold fewer slots of a class at once than the machine
allows, for example to keep its walks from filling every `metal-check` slot:

```json
{ "work_limits": { "metal-check": 1 } }
```

A project limit only lowers its own share: it never raises a class's capacity,
and a `build-manager slot` job a step starts counts against the same limit. A
step held back by it says so, for example `MyProject allows 1 at once`.
`check-project` lists each prepared plan's steps under `work_classes`, with the
class and its source (`adapter`, `project`, `default`, `command`, `effect` or `none`), so
a project adds `work_classes` only where the defaults are wrong.

The classes are `compile`, `metal-check`, `test`, `simulator`, `device` and
`io`, or `none` to never queue. A step's command sees its class in
`BUILD_MANAGER_SLOT_CLASS`, and every class it and its ancestors hold in
`BUILD_MANAGER_SLOT_HELD`. A request inside it for any held class, from a step
or a nested `build-manager slot`, reuses that slot, so nesting never deadlocks. How many of each run at once is the machine's
[`resources/scheduler.json`](../user/configuration-files.md#limit-heavy-work-across-projects).
Waiting for a slot does not spend the step's timeout. The Manager's device
installer and TestFlight upload hold their class only while they work, not
while they wait on a device or App Store Connect; see
[waits outside this Mac](scheduling.md#waits-outside-this-mac).

Every step gets `BUILD_MANAGER_JOBS`, how many parallel jobs it may start: the
core count, or fewer while the host is busy. A step that starts while busy also
has its tools capped there: `CMAKE_BUILD_PARALLEL_LEVEL`, `CARGO_BUILD_JOBS`,
`PYTEST_XDIST_AUTO_NUM_WORKERS` (for `pytest -n auto`), a `-j` in `MAKEFLAGS`
and `-Dorg.gradle.workers.max` in `GRADLE_OPTS`. A step whose command is
`xcodebuild` building or testing gets `-jobs` unless it passes its own. A
lower value the step sets itself is kept. Scripts that start their own
parallel tools, such as an `xcodebuild` inside a shell script, read
`BUILD_MANAGER_JOBS`. The step's result records the cap as `jobs_capped`.

### Shared build helpers

`build_manager.buildkit` holds reusable build helpers, such as packaging an
app, stamping build info and checking signing. Each is headless, uses only
the standard library, and imports no commonUtils when it loads. Building a
project needs a Manager checkout beside it, at `../build-deployment-manager`.

There's one way to use a helper from a step: run it as a command with the
Manager's interpreter, so the plan records which Manager source ran.

```json
{ "id": "package-app", "argv": ["{manager_python}", "-m", "build_manager.buildkit.packaging",
  "zip-app", "tmp/build/App.app", "artifacts/App.zip"], "environment": { "PYTHONPATH": "{manager}" } }
```

A project script that imports a helper instead copies this bootstrap, for
example as `scripts/manager_helpers.py`, and calls `load()`. It is the
supported way in, also from an isolated interpreter (`python3 -I`) in the
project's own dependency context. A test runs it under `-I` and checks that
loading `buildkit.signing` imports only the standard library and these
modules. Loading a helper file by its path is not supported: helpers import
Manager modules when a function needs them.

```python
"""Find the Manager's build helpers: the running Manager's, else the checkout beside this project."""
import importlib.util
import os
from pathlib import Path
import sys

MINIMUM = '1.0'  # The build helper API this project was written against.


def load():
    home = os.environ.get('BUILD_MANAGER_HOME', '').strip()
    if not home:
        checkout = next((folder for folder in Path(__file__).resolve().parents
                         if (folder / 'build-project.json').is_file()), None)
        if checkout is None:
            raise SystemExit('Run this from inside the project checkout, or set BUILD_MANAGER_HOME.')
        home = checkout.parent / 'build-deployment-manager'
    # src/ is the Manager's layout; Python/ is where checkouts before it kept the package.
    source = next((Path(home) / name for name in ('src', 'Python')
                   if (Path(home) / name / 'build_manager' / 'buildkit' / '__init__.py').is_file()),
                  Path(home) / 'src')
    if not (source / 'build_manager' / 'buildkit' / '__init__.py').is_file():
        raise SystemExit(f'The Manager build helpers are missing at {source}. Clone '
                         'build-deployment-manager beside this checkout, or set BUILD_MANAGER_HOME.')
    # A project with its own commonUtils keeps it; otherwise the Manager uses its pinned one.
    own = importlib.util.find_spec('commonUtils') is not None
    # Only this import reads the choice; commands this script starts must not inherit it.
    previous = os.environ.get('BUILD_MANAGER_DEPENDENCIES')
    os.environ['BUILD_MANAGER_DEPENDENCIES'] = previous or ('project' if own else 'manager')
    sys.path.insert(0, str(source))
    try:
        from build_manager import buildkit
    finally:
        sys.path.remove(str(source))  # The package is loaded; the project's own imports stay its own.
        if previous is None:
            os.environ.pop('BUILD_MANAGER_DEPENDENCIES', None)
    buildkit.require(MINIMUM)
    return buildkit
```

Inside a run, every step gets `BUILD_MANAGER_HOME`, the running Manager's
checkout, and `BUILD_MANAGER_PYTHON`, its interpreter. That matters for
captured workspaces: their source sits under
`tmp/build-manager/runs/prepared-*/source`, so the folder beside it isn't the
Manager. Outside a run, the bootstrap finds the checkout beside the project's.

`buildkit.API_VERSION` is `MAJOR.MINOR`. A minor release only adds helpers or
options, and a major one may change or remove them. A project states the
version it was written against in two places, and each fails early with a
clear message:

- `MINIMUM` in the bootstrap, checked when a script loads the helpers.
- `"buildkit_api": "1.0"` in `build-project.json`, checked whenever the
  Manager reads the descriptor: at registration, `check-project` and every plan.

State the version that has every helper and option the project calls. Before
then, an older Manager fails with a clear "too old" message instead of a
`TypeError`.

| Version | Adds |
| --- | --- |
| 1.0 | The build helpers, as `build_manager.buildkit`. |
| 1.1 | `toolchains.unity`, the shared Unity toolchain helper. |
| 1.2 | `signing`: `xcodebuild_arguments`, `export_options`, `resign`, `verify`, `identity`. |
| 1.3 | tvOS bundles (`--platform tvos`), designated requirements and CDHashes (`requirements`, `verify --requirement/--certificate/--cdhash`), Developer ID signing and notarization. |
| 1.4 | `check_profiles` / `check-profiles [--distribution]`; `verify(automatic=True)` / `verify --automatic`, with `resolved` and `profile_changed` on each bundle; `resign(package, None, …)` signs an .app in place, and returns `identity_sha1`; `profile_gaps`, and `installed` on check-profiles rows; `missing_store_profiles`. |
| 1.5 | `signed` in `signing.values`, `False` when the run chose an unsigned build. |

Manager-side changes need no version, because a project gets them from the
values it is given. Examples are the profile ranking by declared
capabilities, the TestFlight key default, and the `settings` commands.

Helpers stay project-neutral: they're named and documented by what they do,
never by a project or game that uses them.

| Helper | Command | What it does |
| --- | --- | --- |
| `packaging.zip_app(app, archive, store=False)` | `packaging zip-app APP ARCHIVE [--store]` or `--find-in FOLDER` | Zips an .app with the .app as the top level, without resource forks, extended attributes or quarantine flags, and refuses an archive that would hold AppleDouble `._` sidecars, which break unpacking on a device. |
| `toolchains.unity.ensure(version, changeset, modules=('ios',))` (API 1.1) | `toolchains.unity ensure VERSION CHANGESET [--module ios ...]`, `list`, `remove VERSION CHANGESET` | Fetches a Unity editor and its platform modules at an exact version and changeset from Unity's public release API into the shared tools folder (`unity/<version>-<changeset>/`), once for every project, and returns the folder. It checks each package's size and checksum and refuses a changeset that doesn't match. Nothing is installed system-wide, and no Unity account is needed. A later module is added beside the editor without fetching it again; a lock keeps two projects from fetching at once. macOS only. |
| `signing.xcodebuild_arguments`, `export_options`, `resign`, `verify`, `identity` (API 1.2); `developer_id_sign`, `developer_id_verify`, `notarize`, `requirements` (API 1.3); `check_profiles`, `verify(automatic=True)` (API 1.4) | `signing xcodebuild-args`, `export-options`, `resign`, `verify`, `identity`, `developer-id-status`, `developer-id-sign`, `developer-id-verify`, `notarize` | Signs, re-signs and verifies iOS and tvOS apps and their extensions and watch apps from the Manager's Apple signing values, checks designated requirements and CDHashes, and signs and notarizes macOS apps for Developer ID; see [Apple signing helper](#apple-signing-helper). |
| `build_info.revision(root)`, `build_info.write(output, kind, bundle_id=, **facts)` | `build_info revision`, `build_info write OUTPUT KIND [--bundle-id ID] [--fact K=V]` | Names the revision a build came from: the plan's captured one inside a run, `git describe` only in a real checkout, else `unknown`, never the live checkout around a capture. `write` stamps it in `build-info-KIND.json` with the time and other facts. |

### Concurrent operations

Each run of a command project prepares its own workspace, so runs of one project
are not serialized by default. Runs of different operations can overlap, and
only resources a step declares make them wait. Operations listed in
`command_caches.operations`, which may include the
[test route](test-manifests.md#manager-test-route)'s operation, hold the project's cache slot
(`project-caches:<project_id>`) for the whole run. A second such run waits,
up to its longest step timeout, until the first ends. Cache removal from
storage review is refused while the slot is held, so a cleanup never deletes a
cache that a build is using. List every operation that reads or writes the
caches, including the project's own Clean operation.

## Small adapter facade

`build_manager.adapter_sdk` exposes API_VERSION, Plan, Phase, load_profile,
save_profile, operations_for, backend_options and serve. It imports neither Qt
nor consumers. Existing module imports remain supported; the facade is an additive
entry point, not a replacement for specialized transport APIs.

`serve(handlers)` dispatches schema-1 stdin JSON to an explicitly supplied mapping.
A handler takes `(values, context)` and returns JSON data or a Plan. Context carries
`settings_profile`, `manager_checkout` and account references. Diagnostics printed
by handlers go to stderr; stdout contains one protocol response. Unsupported
actions fail. The project decides which actions exist and owns their behavior.

Use operations_for/backend_options against the same descriptor the manager reads.
Host-specific and operation-specific backend mappings are resolved identically
on both sides. Projects retain their interpreter, manager version and commonUtils
pin; importing the facade never installs or upgrades anything.

### Retained delivery evidence

`retained_evidence.passed_phase_rows` checks the exact phase IDs an adapter
requires. `select_artifact` matches a declared output to its saved receipt and
can require a canonical copy under the original run's artifact directory. Use
the recorded path when locating a historical copy. `verify_artifact` checks both
paths by default. Set `verify_original=False` when the project's delivery policy
allows a retained copy to outlive its original. Adapters still decide which
gates qualify and how to verify the package and its source.

### Project settings

The `settings` action returns rows keyed by field ID. Each row declares its
effective `value` and can include `origin`, `label`, `description`, `kind`,
`section`, `read_only` and `visible_when`. Supply the effective source even
for read-only rows when it helps explain an identity, derived value or shared
account. The UI uses declared run-field IDs and known setting namespaces to
place rows under user-facing categories. It uses the adapter's section for
other fields. Existing field IDs continue to be the persistence keys.

`save_settings` receives a partial `changes` object. Merge it into the current
checkout settings and validate the resulting configuration. Omitted fields
retain their stored values. Keep credentials as protected references.

An adapter that supports removing checkout profile overrides can opt in per
field by adding a `reset` object to its row. It declares `overridden` (whether a
checkout override is stored, even if masked), `value` (the effective value
without that override, with the same type as the effective row value), and
`origin` (its source). Use the same effective-settings resolver to compute the
fallback so an environment value can remain in effect. The manager sends an
optional `resets` list of field IDs to `save_settings` only when requested. A
field appears in at most one of `changes` and `resets`. Validate both against
the current schema, remove only the specified checkout keys, and commit
the merged result together. Repeated removal of an absent key is safe. Keep
tracked, guarded, credential and signing settings outside this contract.
Adapters without reset metadata keep the existing request shape.

### Apple signing and iCloud

Any iOS project, adapter or command, can use the Manager's shared **Apple
signing** section instead of its own team and profile fields. Declare it at
the top level of `build-project.json`:

```json
"apple_signing": {"bundle_id": "com.example.game", "icloud": true}
```

`icloud` adds an **iCloud saves** switch. The container is
`iCloud.<bundle_id>`, one per app, unless `icloud_container` names another.
The section has the team ID, the development profile and a read-only status
row. A project without its own team inherits the general (host-wide) one, set
with `build-manager settings apple --team TEAM --style automatic` and kept in the
Manager's `configuration/apple-signing.json`. The rows show an inherited value as
coming from the **Manager general setting**; resetting a project's own team
returns it to that. Build values carry `origins` (`team` and `profile`: project,
general or default). **Automatic**, the default profile, picks the installed, unexpired
profile that Xcode's automatic signing will use: one made for the exact app ID
before a team wildcard (`TEAM.*`). This matters for iCloud because a wildcard
profile has no iCloud container. The status row reports a missing team, a
missing or expired profile, a pinned wildcard that Xcode would not use, and a
profile without the container. The Manager keeps these `apple.*` values in the
project's private `profile.json`, beside the project's own values, and never
sends them to an adapter's `save_settings`.

With **Automatic**, a new test device needs no visit to the Apple Developer
site. Before a build receives its values, the Manager checks the iPhones and
iPads the run installs to: the recipients of its selected destinations (see
`apple_signing.run_devices`). Other connected devices are not required, so a
Simulator-only plan needs no device in the profile, and an old device plugged
in beside the others that Xcode cannot register fails nobody's build. If a
recipient is missing from the profile, or the
profile lacks the iCloud container, the Manager builds a one-file app with
automatic signing, `-allowProvisioningUpdates` and
`-allowProvisioningDeviceRegistration`. Xcode then registers each device,
enables the container on the App ID and installs a fresh "iOS Team
Provisioning Profile". A failed refresh, for example with no account in
Xcode › Settings › Accounts, becomes one of the `problems`, and is not retried
for 10 minutes.

The profile is also kept ready for the other devices in **Manager settings ›
Devices**, so sending a build to one of them later needs no rebuild. When a
listed device is missing and Xcode can reach it, the same refresh runs for it,
and Xcode then includes every device registered with the team. A listed device
that is away or refused never becomes a problem, and is not tried again for 6
hours. The run still installs only to its recipients.

A pinned profile is never refreshed. Run the same refresh by
hand with `python -m build_manager.apple_signing BUNDLE_ID TEAM --icloud
--refresh`.

The section also has a switch for each capability in `CAPABILITIES`:
**Extended Virtual Addressing** and **Increased Memory Limit** so far. Turn on
Extended Virtual Addressing when the app reserves guest or emulator memory at a
fixed high address. Without it, iOS refuses that reservation on some iPhones.
`"entitlements": [...]` in the declaration sets the switches' defaults, and
names that have no switch are always requested. The Manager's profile refresh
asks Xcode for every capability that is on, and Xcode adds it to the App ID
and the profile.

An app with extensions (share, widgets, widget actions) or a watch app
declares each extra bundle in `targets`. `app_groups` (`group.…` identifiers)
and `keychain_groups` (without the team prefix) may be declared for the app and
for each target:

```json
"apple_signing": {"bundle_id": "com.example.game", "icloud": true,
                  "app_groups": ["group.com.example.game"],
                  "targets": [{"name": "widget", "bundle_id": "com.example.game.widget",
                               "app_groups": ["group.com.example.game"]},
                              {"name": "watch", "bundle_id": "com.example.game.watchkitapp",
                               "platform": "watchos"}]}
```

A target's bundle ID starts with the app's. It follows the app's team and
always uses Automatic; its capabilities are those it declares. Each target is
resolved, refreshed and verified on its own. A watchOS target's refresh seed is
a watch app (SDK `watchos`, device family 4), and connected iPhones are not its
destinations.

The app itself may set `"platform": "tvos"`. An iOS app with a tvOS version
declares it as a target with `"platform": "tvos"`, which may share the app's
bundle ID: `{"name": "tv", "bundle_id": "com.example.game", "platform": "tvos"}`.
Bundles are told apart by bundle ID and platform family: an iOS app with its
extensions and watch apps, or a tvOS app with its extensions. Each platform
uses only profiles Apple made for it. A tvOS refresh seed builds a tvOS app
(SDK `appletvos`, device family 3). A tvOS profile must cover the Apple TVs
selected for the run, which reach the build as `BUILD_MANAGER_TVOS_DEVICES`:
when it misses one, the seed builds to that Apple TV, which registers it with
the team and remakes the profile before the project's own build. An Apple TV
that isn't reachable then is skipped, and the build's signing check names it.
A profile without a declared App Group is a problem and starts
a refresh, which asks Xcode for the group. Development builds never use an App
Store profile, and distribution never uses a development one.

##### Builds that can also be unsigned

List the operations that can build either way:

```json
"apple_signing": {"bundle_id": "com.example.game", "icloud": true,
                  "signed_choice": ["Build Mac App"]}
```

Choose work then shows **Signed** and **iCloud sync** for those operations. Both
are saved per preset, and both are on by default. iCloud sync starts from the
project's own **iCloud saves** setting. While Signed is off it is greyed out and
keeps its value. A project without `"icloud": true` always shows it greyed out,
with the reason. From the command line, pass `--run-value apple.signed=off` or
`--run-value apple.icloud=off`.

The step reads the result, never the two inputs. Both keys are `apple.*` in
`BUILD_MANAGER_SETTINGS`, or in the request's `apple_signing` without the prefix:

| Run | `apple.signed` | `apple.icloud_container` |
| --- | --- | --- |
| Signed, iCloud sync on | `true` | the container |
| Signed, iCloud sync off | `true` | `""` |
| Not signed | `false` | `""`, whatever iCloud sync holds |

- An unsigned run also gets an empty `profile` and no entitlements, App Groups,
  keychain groups or `problems`, so a missing profile never stops it. It keeps
  `team` and `xcodebuild_authentication`, for a separate Developer ID step.
- With iCloud sync on, `icloud_container` is still empty when the profile lacks
  the container; `problems` then says so.
- `signed` is sent only by projects that declare `signed_choice`. Read a missing
  value as `true`, as `buildkit.signing.values` does.
- `signing resign`, `xcodebuild-args` and `export-options` refuse an unsigned run.
- A delivery is always signed. Turning either input off for one, or for an
  operation that isn't listed, is an error.

Builds receive the resolved values:
- `team`, `bundle_id`.
- `signed`: see [above](#builds-that-can-also-be-unsigned).
- `profile`: the UUID, or empty when none is usable.
- `icloud_container`: empty when off or unavailable.
- `entitlements`: the capabilities that are on.
- `app_groups`, `keychain_groups`.
- `targets`: one row per target with its `name`, `platform`, `profile` and the
  same capability fields.
- `platform` and `distribution_profile` for the app; each target row also has
  its own `distribution_profile`, the newest installed App Store profile for its
  bundle and platform.
- `distribution`: `{bundle_id: UUID}` of those for the app's own platform family.
  When several are installed, the one that grants everything the bundle declares
  wins, then the latest to expire, then the newest. Xcode's own Team Store
  profile often lacks capabilities that a hand-made one adds.
- `xcodebuild_authentication` and `problems`, which include each target's
  problems prefixed with its name.

Adapter projects get them as `apple_signing` in `plan`, `journey_plan`,
`verification` and `retained_delivery_plan` requests. Command projects get them
as `apple.*` keys in `BUILD_MANAGER_SETTINGS`. Sign, re-sign and verify with
[`buildkit.signing`](#apple-signing-helper) rather than in project code; refuse
a device build while `problems` is not empty. Check a checkout outside the
Manager with `python -m build_manager.apple_signing BUNDLE_ID TEAM --icloud`.

#### Apple signing helper

`build_manager.buildkit.signing` (build helper API 1.2; tvOS, requirements and
Developer ID need 1.3; check-profiles, in-place resign and `verify --automatic`
need 1.4) turns those values into
what a build needs. It reads `BUILD_MANAGER_SETTINGS`, or takes a bridge
request's `apple_signing` mapping through `signing.values(mapping)`. Run by hand
outside a Manager run, where `BUILD_MANAGER_SETTINGS` isn't set, it reads the
Manager's own settings instead. It uses the registered project whose checkout
holds the working folder, resolved from installed profiles without a refresh,
or else the general team, plus the team's stored App Store Connect key. A
release tool run by hand then sees the same team and key as a run; the values'
`source` says which it used.

| Task | Command | Python |
| --- | --- | --- |
| Sign an `xcodebuild build` or `archive` | `signing xcodebuild-args [--distribution] [--platform tvos]` prints `{"argv": [...]}` | `xcodebuild_arguments(values, distribution=False, platform=None)` |
| Export an archive for TestFlight | `signing export-options OUTPUT.plist [--automatic] [--platform tvos]` | `export_options(values, automatic=False, platform=None)` |
| Re-sign a prebuilt `.app`, ZIP or IPA (CMake, Unity, manual bundles, an unsigned guest build) | `signing resign PACKAGE [OUTPUT] [--distribution] [--entitlements FILE]`; without OUTPUT, an .app is signed where it is | `resign(package, output, values, distribution=False, extra=None, devices=())`, with `output=None` for in place |
| Verify a signed app and every nested bundle | `signing verify PACKAGE [--distribution] [--automatic] [--requirement] [--certificate SHA1] [--cdhash PATH=HASH]`, exits 1 on problems | `verify(package, values, distribution=False, automatic=False, devices=(), requirement=False, certificate=None, cdhashes=None)` |
| Check the profiles a build would use, before there is a package (planning) | `signing check-profiles [--distribution] [--platform tvos]`, exits 1 on problems | `check_profiles(values, distribution=False, devices=(), platform=None)` |
| Pick a keychain identity | `signing identity [--distribution \| --developer-id] [--profile UUID]` | `identity(profile=None, purpose='development', team='')` |
| Check that a Mac can sign and notarize for Developer ID | `signing developer-id-status` | `developer_id_status(values)` |
| Sign a macOS app for distribution outside the App Store | `signing developer-id-sign APP [OUTPUT.app] [--entitlements FILE]` | `developer_id_sign(app, values, output=None, entitlements_file=None)` |
| Verify a Developer ID app | `signing developer-id-verify APP [--signed-only] [--cdhash PATH=HASH]`, exits 1 on problems | `developer_id_verify(app, values, notarized=True, cdhashes=None)` |
| Notarize and staple an `.app`, ZIP, disk image or installer | `signing notarize PATH [--no-staple]` | `notarize(path, values, staple=True)` |

Development arguments use Automatic signing with the team, Apple Development,
`-allowProvisioningUpdates`, `-allowProvisioningDeviceRegistration` and the
stored App Store Connect key. Distribution arguments use Manual signing, Apple
Distribution, and each bundle's installed App Store profile. xcodebuild applies
command-line settings to every target, so bundle IDs and profiles travel as
variables that the project's build settings reference:

- `BUILD_MANAGER_BUNDLE_ID` and `BUILD_MANAGER_BUNDLE_ID_<NAME>`, for example
  `PRODUCT_BUNDLE_IDENTIFIER = $(BUILD_MANAGER_BUNDLE_ID_WIDGET)`.
- `BUILD_MANAGER_PROFILE` and `BUILD_MANAGER_PROFILE_<NAME>` with
  `--distribution`, for `PROVISIONING_PROFILE_SPECIFIER`.

`DEVELOPMENT_TEAM` comes from the arguments, so project files hard-code no
team.

Signing never copies a large bundle:
- `verify` reads an .app where it is.
- `resign APP` signs it in place.
- An .app OUTPUT starts as an APFS clone of the input (`cp -c`), which shares
  its blocks, and is signed there.
- A ZIP or IPA OUTPUT is packed from a clone made beside it.
  An IPA's first entry is the app's `Info.plist`, which App Store tooling reads
  first, so a project needs no re-zip.
- A ZIP or IPA input is unpacked once, beside the output.
- `developer-id-sign APP OUTPUT.app` clones the same way.

On a volume without clones, a plain copy is the fallback.

Re-signing embeds each bundle's profile and signs inside out:
1. Each bundle's own frameworks and dylibs.
2. Each app extension and watch app, with its own profile and entitlements.
3. The app.

The entitlements are only those declared, each checked against the profile:
the exact app ID and team, `get-task-allow` or `beta-reports-active` as the
profile sets them, capabilities, App Groups, keychain groups, and the iCloud
container (Development or Production environment). `keychain-access-groups` is
written only when `keychain_groups` is declared, even when a wildcard profile
would grant it. `resign` returns the identity's name and SHA-1 (`identity_sha1`),
for the app and for each bundle. `--entitlements FILE` adds
keys the profile must also grant, such as `aps-environment`. A bundle that
`apple_signing` doesn't declare is refused.

One identity signs every build. Of the keychain's valid identities of the right
kind (Apple Development, Apple Distribution or Developer ID Application), the
helper takes those whose certificate belongs to the team, and of those the most
recently issued. With a profile, only the certificates the profile lists count.
Team membership comes from the certificate's subject OU, because an Apple
Development certificate is named with the person's ID, not the team's. Xcode's
automatic signing picks the same identity, so every install shares one
certificate and one expiry. A new certificate is used as soon as it is in the
keychain. Signing is always by SHA-1, never by name, so two identities with one
name are never ambiguous.

`check-profiles` reports a profile that doesn't list the newest certificate,
with the fix. For an Xcode-managed profile, a build with `xcodebuild-args`
regenerates it, and so does the Manager's refresh before a run, which treats such
a profile as stale. A hand-made profile has to be edited on the Apple Developer
site. Until then, `resign` signs with the newest certificate the profile does
list. `verify` accepts an Xcode-managed development profile that Xcode
regenerated mid-build, as `--automatic` does, because only Xcode embeds one other
than the profile it was given.

Verification checks:
- The signature.
- Each bundle's embedded profile: kind, team, app ID and expiry, and it must
  grant every declared capability, App Group, iCloud container and keychain
  group. The bundle must be signed with a certificate that profile names.
- The embedded profile must also be the one the Manager resolved (`profile`, or
  `distribution_profile` with `--distribution`). The exception is `--automatic`
  (`automatic=True`), for a build Xcode signed itself: `xcodebuild-args` for
  development, or `export-options --automatic`. Xcode may make or refresh a
  profile mid-build, so any profile that passes the other checks is accepted.
  Each bundle row reports the embedded UUID (`profile`), the one resolved
  before the build (`resolved`) and `profile_changed`. Keep the exact check for
  `resign` and manual signing.
- For development, the connected devices (`BUILD_MANAGER_IOS_DEVICES`).
- The signed entitlements.

It lists declared targets missing from the app (watch apps excepted). `resign`
and `verify` read the platform from the built app, so a tvOS app uses the tvOS
bundles; `--platform tvos` does the same for xcodebuild and export options. The
build's own app also gets the unsuffixed variables, so a tvOS app named `tv`
gets both `BUILD_MANAGER_BUNDLE_ID` and `BUILD_MANAGER_BUNDLE_ID_TV`.
`apple_resign`, the command that signs a guest build here, delegates to this
helper.

`verify --requirement` adds `code` to the report: each bundle, framework and
dylib with its identifier, designated requirement and CDHash. Each must satisfy
`identifier "<id>" and anchor apple generic and certificate leaf[subject.OU] = "<team>"`,
checked with `codesign --verify -R`. Only that check counts. The designated
requirement is reported as codesign wrote it, and its wording varies: for Apple
Development and Apple Distribution it names the certificate's CN, for
Developer ID the team. `--certificate SHA1` adds
`certificate leaf = H"<SHA1>"`, pinning the identity a reviewed plan chose.
`--cdhash` compares a recorded CDHash, keyed by the path from the app's folder
(`Game.app/Frameworks/Engine.framework`) or by identifier.

Developer ID signing, for macOS apps outside the App Store, needs only the team,
not a profile. Problems with the iOS signing don't stop it.
- `developer-id-sign` uses the team's Developer ID Application identity with
  the hardened runtime and a secure timestamp. It signs inside out:
  1. Loose Mach-O files, found by their header. Each gets the stable identifier
     `<app id>.<file name>`.
  2. Nested apps, frameworks, extensions, XPC services and plug-ins.
  3. The app, with `--entitlements`. Entitlements with `get-task-allow` are
     refused.
- `developer-id-verify` checks:
  - `codesign --verify --strict --deep`.
  - Each piece's Developer ID authority, hardened runtime, timestamp,
    requirement and CDHash.
  - Unless `--signed-only`: `spctl --assess --type execute` and
    `stapler validate`.
- `notarize` zips an app with `ditto`, submits it with `xcrun notarytool submit
  --wait` and the Manager's App Store Connect API key (the key xcodebuild gets),
  and staples the ticket. For a ZIP, it staples the app inside and zips it
  again. A rejection names the notary log's issues.
- `developer-id-status` names what this Mac lacks: the team, a Developer ID
  Application certificate for it, or the key.

## Shared guest execution

`build_manager.guest_workload` provides:

- `prepare_windows(client, vm, output, tools, **runtime)`: supplied pinned tools,
  a fresh ownership token, and a durable preparation receipt. Failure preserves
  the exact token for reconciliation. Existing receipt paths are never overwritten.
- `LinuxSession(client, vm, uid, gid)`: an explicit ready Linux guest account and
  a fresh owned workspace using the existing Parallels admission mechanisms.
- `WindowsSession(client, prepared)`: a prepared Windows tools receipt and unique
  source, reports and virtual environment paths for each operation.
- `run_workload(...)`: source staging, isolated environment preparation, project
  dependency setup, plan submission, result collection and conditional cleanup.
- `execute_plan(...)` and `GuestResultLifecycle`: the same submission/evidence
  mechanisms for existing adapters with specialized container or platform setup.

VM creation, OS bootstrap, selection and ownership still live in vm/vm_bootstrap
and the Test machines UI. A session does not silently choose, start, adopt or
replace a VM. The caller explicitly selects a ready guest and verifies its required
OS/architecture. Windows tool preparation explicitly starts its selected guest. The preparation
receipt is locked to prevent concurrent attempts from replacing its ownership record.
Source membership, toolchain pins, dependency recipes, native checks, release
gates, power policy and output retention remain project-owned.

For run_workload, supply `session`, `snapshot`, explicit `members`, a fresh local
`directory`, captured `source`, `backend`, `environment`, cancellation Event,
`prepare(session, execute)` and `make_plan(session)`. Linux additionally supplies
`toolchain={"python": "...", "uv_version": "..."}`. Windows takes its base
interpreter from the prepared receipt and creates a fresh venv per operation.
The project setup callback installs its dependencies and the selected manager into
that interpreter using `execute(argv, environment, timeout)`. The plan callback
uses session.source, session.python and session.reports for remote paths.

An uncertain transfer is inspected by the existing transport. Workload commands
are never blindly replayed. A nonzero setup exit stops before test submission.
Source/backend and plan identity must match the collected report; a passing report
must include every required phase. Collection precedes cleanup. Failed collection
preserves remote evidence; cleanup failure makes the overall result fail.
Cancellation before staging touches no guest. Bootstrap or execution failure still
attempts evidence recovery for the owned workspace.
Unexpected setup-callback exceptions also produce a failed result. Windows results
identify the operation removed by cleanup and explicitly retain the separately
prepared public tools workspace; they do not claim that base workspace was deleted.

Existing Logistics backends use shared plan submission, result collection/cleanup
and Windows tool preparation, retaining their container setup, source recipe,
manager-pin installation and application test policy. New integrations can use the
complete session runner without copying Logistics' backend modules.

### Preserve history when changing a result directory

`results` is the descriptor's checkout-relative default for new runs. Declare prior
run directories in the optional `legacy_results` list to include their existing
records in History and storage review. The Manager leaves saved plans, artifacts
and hold owner paths at their original locations. Use an absolute path from
History with `storage --retire-workflow` when multiple roots contain the same run
name. A unique run name still works. For command projects, storage review also
lists `prepared-*` workspaces in earlier result roots, named with the root's
checkout-relative path, so they can be removed after a move. Automatic
maintenance after a run only trims workspaces in the current `results` root.

Changing the descriptor changes its digest. Exact-path review and continuation
can still use the original plan and artifacts. Automatic adapter storage
maintenance requires the original descriptor identity and reports a separate
failure if the current descriptor differs. Refreshing registration preserves
that check.

To preserve eligibility for saved-plan maintenance across a writer change,
select the `tmp` results layout in the checkout's private registration.
Manager keeps the raw descriptor digest as the adapter identity and includes the
descriptor root, `tmp/build-manager/runs/` and the earlier
`tmp/test-results/build-manager/` in History and storage review. Cleanup still observes active locks, `.keep` pins and workflow holds.
Retirement uses the selected run's original hold owner.

Once a registration has opted in, API-1 plan preparation requests include
`results_directory` in their top-level context. A custom adapter can use this
absolute checkout-local directory for its own per-run evidence. Direct project
launchers own their output configuration. Command projects prepare their source
and artifacts in the selected directory. CLI `run --output`, explicit `start
--output` and retained-run continuation keep their caller-selected locations.
The adapter's `storage_maintenance` action applies project-wide policy after
execution releases its leases. The optional `run_storage_maintenance` action
takes precedence for CLI runs and receives `values.run` with the
plan identity, workspace and output directory. The same request provides the
registered results directory and `manager_python`, the current Manager Python
interpreter, when available. A policy that acts on the completed run must
recheck the saved result under the run and workspace locks. The original
`storage_maintenance` request remains unchanged. See the [CLI layout commands](../user/cli.md#maintain-a-checkout-and-its-results).

## Checkout folder layout

Projects keep generated files under one ignored `tmp/` folder with a fixed map,
so a person browsing the checkout can tell what each folder holds and cleanup
works on whole folders:

| Folder | Owner | Contents and cleanup |
| --- | --- | --- |
| `tmp/build-manager/runs/` | Manager | One folder per run, `<UTC date>-<time>-<operation>-<id>`, holding `plan.json`, `result.json`, logs, evidence and declared artifacts. Command projects' `prepared-*` source captures also live here. Clean through storage review, which keeps `.keep` pins, holds and active runs. |
| `tmp/build/` | Adapter | Build trees, device workspaces and caches. Rebuildable; adapters describe them as caches or outputs. |
| `tmp/evidence/<id>/` | People and agents | Evidence from checks run outside a Manager run folder, including adapter device captures. Declare it in `test_evidence`. |
| `tmp/scratch/` | People and agents | Throwaway scripts, notes and logs. Delete freely. |

Declare `"results": "tmp/build-manager/runs"` and list earlier result folders in
`legacy_results` so History keeps them. The Manager writes
`tmp/build-manager/README.md` with this map when it first creates a run there.
The GUI stages a plan as a hidden `.<run>.plan.json` beside the run and removes
it once the run has saved its own `plan.json`; cancellation markers are hidden
the same way. Keep `/tmp/` in the project's `.gitignore`.

## Validation and compatibility

Run `test_command_project.py`, `test_adapter_sdk.py`, `test_guest_workload.py`, the
registration/onboarding contracts, then the complete isolated manager contracts.
Consumer compatibility must use the consumer's own interpreter/commonUtils and
explicitly identify a candidate manager if testing uncommitted manager changes.
Do not update a dependency pin to an uncommitted or unavailable revision.

Portable guest tests inject staging, setup, execution, retrieval and cleanup
failures. They do not certify native VM bootstrap, OS tools or platform acceptance.
Native checks require explicitly authorized dedicated guests; held VMs and personal
devices remain excluded. Keep new checkout-local logs under ignored `tmp/evidence/<run-id>/`.

[Developer guide](development.md)


Optional custom actions can be listed in `adapter_actions`. The GUI enables
verification/storage controls only when declared (legacy verification remains
available when the field is absent). Declare both storage_inventory and
delete_storage for a complete manual cleanup workflow. Command projects with
`command_storage` expose inventory and automatic maintenance. The explicit check-project command is
their readiness diagnostic. `check-project --prepare` also checks applicable named
suite requests without executing the returned plans.
