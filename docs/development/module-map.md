# Module map

Every module in `src/build_manager/`, grouped by responsibility. Each
module's docstring is the authoritative one-line summary; this page is the
index. `test_module_map.py` fails when a module is added without a row here.

**Headless** modules never import Qt, a project adapter or a project's
dependencies; they run in the CLI, automation clients, relays and adapter
subprocesses. **Qt** modules are the `*_ui.py` files plus `app.py`, `ui.py`,
`ui_components.py`, `manager_style.py`, `run_session.py` and
`workflow_icons.py`. See [architecture](architecture.md) for how a run flows
through them.

The `buildkit/` subpackage holds the reusable, headless build helpers that
project steps run as `python -m build_manager.buildkit.<helper>`; see
[shared build helpers](project-integration.md#shared-build-helpers).

## Entry points

| Module | Role |
| --- | --- |
| `__init__` | Package guard for the pinned commonUtils; lazily exports `Phase`, `Plan` and `Executor`. |
| `__main__` | `python -m build_manager`: execute one selected trusted plan. |
| `cli` | `build-manager` command-line interface; see [CLI](../user/cli.md). |
| `cli_failures` | Bounded log of failed planning and run commands with their reasons. |
| `api` | `ManagerAPI` automation facade; see [automation API](automation-api.md). |
| `app` | `build-manager-gui` desktop window: Home, run tabs and windows. |
| `run_relay` | Keeps a run going after the window that started it closes. |
| `contracts` | Contract test runner: one interpreter per test module. |

## Plans, execution and recording

| Module | Role |
| --- | --- |
| `models` | `Phase` and `Plan` contracts and plan identity. |
| `identifiers` | Shared identifier grammar for steps, fields, suites and owners. |
| `executor` | Dependency-ordered execution, process ownership and cleanup. |
| `scheduling` | Pure admission, skip and final-status decisions. |
| `resources` | Host-wide resource slots across Manager processes. |
| `scheduler` | Host-wide work classes (`class:<name>` resource slots), their machine capacities in `resources/scheduler.json`, and `build-manager slot`. |
| `test_workers` | Opt-in test worker reservations. |
| `locking` | Workspace lock policy over commonUtils locks. |
| `run_recording` | `result.json` persistence and attempt timing. |
| `run_activity` | Headless words for what a run does now: its step and time, its place in the host line, or why it failed. |
| `run_state` | Phase facts and event buffering for live and retained runs. |
| `event_stream` | Versioned inventory event transport for CLI, API and UI. |
| `cancellation` | Run-local cooperative cancellation requests. |
| `workflows` | Durable step recovery and artifact-scoped effect review. |
| `infrastructure_recovery` | One opted-in recovery of a repeatable test unit. |
| `redaction` | Environment-aware log and report redaction. |
| `identity` | Manager, commonUtils and checkout source identity. |
| `process_identity` | Rechecks a persistent process before touching it. |
| `native_commands` | Synchronous POSIX commands with descendant cleanup. |
| `windows_process` | Windows child ownership through a job object. |
| `versions` | Local monotonic version reservations. |

## Projects, adapters and settings

| Module | Role |
| --- | --- |
| `registry` | Private project registrations; descriptors are read, never imported. |
| `bridge` | `ProjectBridge`: calls into a trusted adapter's own interpreter. |
| `bridge_process` | Bounded bridge transport and process-group teardown. |
| `adapter_sdk` | API-1 facade that adapters import. |
| `onboarding` | Scaffolding and staged readiness diagnostics. |
| `project_tooling` | Project-owned bootstrap status and repair. |
| `project_init` | `build-manager init`: scaffolds the standard layout and a passing descriptor, writing only missing files. |
| `project_layout` | Checks a checkout against the standard project layout from Git's file lists, for check-project; validates `layout.upstream`. |
| `interpreter_probe` | Local interpreter prerequisite inspection. |
| `local` | Compatibility import for interpreter probing. |
| `command_project` | Declarative command projects from `build-project.json`. |
| `step_names` | Finds undefined names in the Python files command steps run, with `symtable`, for warnings in `check-project` and plans. |
| `command_settings` | Settings for command projects. |
| `command_journey` | Delivery journeys for command projects. |
| `command_storage` | Retention of command-project workspace scratch and stale unfinished workspaces. |
| `disk_guard` | Free-space floor before a command capture: applies storage retention across command projects, then refuses. |
| `cli_install` | The `build-manager` command on PATH: `where`, a check that it runs this Manager, and the wrapper `tooling --install-cli` writes. |
| `command_caches` | Declared checkout caches of a command project: listing, keep patterns, removal, and the cache slot its writing operations hold. |
| `digests` | Scoped artifact digest reuse keyed by file identity and change time. |
| `settings` | Versioned non-secret settings layers and migration. |
| `profiles` | Profile values, precedence and private JSON writes. |
| `credentials` | Rejects secret values; credentials stay protected references. |
| `configuration_files` | One-time publication of the editable configuration tree. |
| `shared_resources` | Manager-wide accounts and test machines. |
| `device_catalog` | Editable device labels and the per-device "open after install" choice. |
| `hosts` | Host policy for targets and backends. |
| `providers` | Delivery provider contract. |
| `journeys` | Versioned journey intent and evidence contracts. |
| `preparation` | Normalizes workflow choices into preparation requests. |
| `submodule_sync` | Opt-in update of ticked submodules to their followed branch before a plan captures, committing only their pins; Project settings rows and the per-checkout lock. See [submodule updates](submodule-updates.md). |
| `proposed_workflow` | Non-executable workflow sketches from UI choices. |
| `run_fields` | Declared non-secret per-run inputs. |
| `test_route` | Opt-in Manager test route from `build-tests.json`. |
| `test_manifest` | Declarative project test inventory. |

## Tests and evidence

| Module | Role |
| --- | --- |
| `test_results` | JUnit ingestion for declared reports. |
| `test_progress` | Advisory test-runner progress events. |
| `reporting` | Stdlib JUnit production for project runners. |
| `evidence` | Compatibility imports for authenticated receipts. |
| `evidence_cache` | Authenticated local test receipts. |
| `attestations` | Publicly verifiable receipt exports. |
| `diagnostics` | Bounded failure diagnosis and sharing projection. |
| `manager_diagnostics` | Private GUI crash and error records. |
| `consumer_acceptance` | Cross-consumer acceptance plans. |
| `dependency_sources` | Exact committed dependency transfer. |
| `retained_checks` | Read-only review of old checks. |
| `retained_evidence` | Required gates and artifacts from a saved run. |

## History, storage and retention

| Module | Role |
| --- | --- |
| `history` | Saved-run discovery and report validation. |
| `source_freshness` | Whether a project's newest completed run was built from its checkout's latest commit, from Git alone, for Home's **Latest changes** column. |
| `retention` | Bounded retention, holds and leases for owned directories. |
| `run_retirement` | Reviewed retirement that releases a run's holds. |
| `test_storage` | Result-folder inventory, run names and deletion. |
| `storage_inventory` | Headless storage review. |
| `storage_cleanup` | Reviewed cleanup orchestration. |
| `bulk_cleanup` | Cache, build-output and saved-run file analysis, kept-space reasons and cleanup across every registered project; read-only simulator space by owner. |
| `project_space` | Disk-space breakdown for one project. |
| `xcode_derived_data` | Finds and removes Xcode DerivedData whose recorded workspace in a checkout's `tmp/` no longer exists. |
| `coredevice_deltas` | Keeps the newest CoreDevice stashed app copy per app and device and removes the superseded ones, never during a `devicectl` install; reports a macOS privacy block instead of failing. |
| `instruments_scratch` | Finds and removes the idle `instruments*.ktrace` scratch that xctrace and Instruments leave in the user temp folder, never while a recording runs. |

## Delivery and devices

| Module | Role |
| --- | --- |
| `deployment_commands` | Interactive project deployment commands. |
| `retained_delivery` | Fresh delivery from retained inputs. |
| `activity` | Live records of device transfers, runs and emulators, written by whichever process does the work and read by every window. |
| `install_progress` | Whether an install is still moving: counts the bytes sent through a device's tunnel, stops a stuck copy, and sizes the limit where nothing can be measured. |
| `device_install` | Installs one package on one iOS or Android device, then opens it only with `--open`; `reconcile` settles an install whose outcome is unknown. |
| `device_notice` | Marker lines a device install prints when a locked or unreachable device must be unlocked or woken; parsed into `waiting_for_device` events. |
| `reconcilers` | The Manager's `reconcile` callback for `resume --reconcile` and History: settles unknown device installs, refuses other steps. |
| `kept_builds` | A copy of each app's newest installable build, so storage cleanup never forces a rebuild. |
| `expiry` | What stops working soon: TestFlight builds, App Store profiles and development copies on devices. |
| `latest_install` | Installs the newest kept build of apps already on a device, each as an ordinary saved run. |
| `running_devices` | Running simulators and emulators, the project using each, and their screens. |
| `device_inventory` | Devices tab data: catalog devices, verified installs from saved runs, captured-source comparisons and read-only reachability. |
| `device_retry` | Reviewed device reinstallation. |
| `delivery_steps` | Which steps deliver (deploy, upload, publish, connection, journey destination steps), whether a run's build passed, and the display-only `passed_partial` (Passed\*) state with its note. |
| `pending_installs` | Device installs a run could not do because the device was locked or away: the `pending_installs` and `outcome` a run records, and `build-manager install-pending`, which finishes them now or as devices come back. |
| `app_launch` | Recognises the builds a run retained and opens one here: a macOS app, an iOS Simulator app in one of Xcode's own simulators, an APK in the user's Android emulator, or a Linux/Windows program on that system, plus the checkout's own launch script for this system; never on test infrastructure. |
| `apple_devices` | CoreDevice commands. |
| `legacy_ios` | iPhones and iPads on iOS 16 and older, which CoreDevice cannot reach: listing, installing and copying into an app's Documents over USB through the external pymobiledevice3 tool. |
| `apple_signing` | Apple signing settings for the app and its extension and watch targets, profile resolution (development and App Store) and Xcode-driven profile refresh. |
| `apple_resign` | Signs an unsigned iOS app on the host with the project's resolved development profile and certificate, for apps built elsewhere. |
| `mac_guest` | The macOS build machine: owns, creates and recreates a Parallels macOS guest with an older Xcode (receipt, restore image, Xcode archive), reaches it by SSH, builds there unsigned and, with `build-ios`, signs and checks iOS apps on the host. |
| `apple_simulators` | Simulator lifecycle. |
| `simulator_ledger` | Records of simulators projects created or adopted. |
| `simulator_pool` | Shared simulators the Manager lends to tests, one lease per slot, reset after each lease. |
| `android_emulators` | Disposable Android emulator lifecycle. |
| `android_runner` | One supervised emulator session. |
| `app_store_connect` | App Store Connect signing and HTTP transport. |
| `testflight` | TestFlight upload and tester group assignment. |
| `firebase` | Firebase CLI transport. |
| `firebase_tools` | Pinned Node and Firebase CLI in the tools cache. |
| `fleet` | `build-manager fleet`: which registered projects moved on since their last delivery, and their `start` runs, all at once. |
| `step_slots` | Slots a Manager tool holds only while it works: a device install or TestFlight upload takes its step's slots for real work and gives them back while it waits on a device or App Store Connect. |
| `work_queue` | The host-wide waiting line for work-class slots: ranks waiting jobs by priority, age and each project's fair share, and records which project holds each slot. |
| `idle_reaper` | Shuts down booted simulators that no lease or host client has used past their kind's idle timeout, and logs each shutdown with its reason. |
| `vm_reaper` | The same passes for the checkout's own VMs: use markers, host-process and provisioning-lock checks, and a clean shutdown past `vm_minutes`. |
| `host_load` | Samples the host load while each step runs, marks a timeout under overload as starved, and waits for the load to fall before its one retry. |
| `host_tools` | Gives every phase the Manager's pinned Node and Rust first on PATH, plus the installed Android SDK and JDK; records which Node and Rust a step ran; probes inherited build tools such as ccache and bypasses a broken ccache; `tooling --shared` reports and repairs them; `ensure` installs a project's declared `host_tools` before its steps. |
| `google_play` | Google Play internal testing. |
| `github` | GitHub repository transport. |
| `cpython_mobile` | CPython mobile preparation. |
| `cpython_testbed` | Disposable CPython testbed setup. |

## Guests, VMs and containers

| Module | Role |
| --- | --- |
| `guest` | Owned Linux guest child lifetime. |
| `guest_progress` | Transport heartbeats. |
| `guest_tools` | Isolated guest tool preparation. |
| `guest_workload` | Guest workload lifecycle over transports. |
| `linux_stage` | Receipt-bound source transfer into a guest. |
| `parallels` | Parallels guest transport. |
| `vm` | Dedicated Parallels test machines. |
| `vm_bootstrap` | First-boot resources for test guests. |
| `windows_guest` | Owned Windows guest workspaces. |
| `windows_signin` | Console sign-in for the Windows test account. |
| `containers` | Rootless Podman commands and container cleanup. |

## Presentation helpers (headless)

| Module | Role |
| --- | --- |
| `workflow_graph` | Display-graph layout and connector routing. |
| `workflow_presentation` | Workflow labels and predicted display states. |
| `grouped_workflow` | Task grouping for the dormant nested card browser. |
| `plan_summary` | Presentation data for a retained plan. |
| `review_presentation` | Review data without Qt. |
| `approval_summary` | Approval card data. |
| `continuation_actions` | Continuation choices and guidance. |

## Qt user interface

| Module | Role |
| --- | --- |
| `ui` | Project panel: choose work, review, progress and results. |
| `ui_components` | Shared buttons, headings and action strips. |
| `manager_style` | Application style, splitter grips and palettes. |
| `palette_ui` | Palette refresh after a theme change. |
| `app_events` | One application event filter shared by font, palette and theme refreshers. |
| `devices_ui` | Home's Devices tab. |
| `notifications` | Optional desktop notifications for finished runs and transfers while a window is open. |
| `transfers_ui` | The Devices tab's Transfers list and the detached install it starts. |
| `send_build_ui` | The Send to device window: which test devices get a saved run's build. |
| `live_view_ui` | A view-only window showing a simulator's or emulator's screen. |
| `home_ui` | Home screen: Projects tab. |
| `history_ui` | Saved-run list. |
| `configuration_ui` | Choose work. |
| `configuration_source_ui` | Source choice widgets. |
| `configuration_delivery_ui` | Delivery groups in Choose work. |
| `presets_ui` | Preset picker. |
| `run_fields_ui` | Per-run inputs. |
| `recipient_ui` | Run recipients. |
| `review_ui` | Review plan and results inspector. |
| `approval_ui` | Delivery approval. |
| `continuation_review_ui` | Continuation verification. |
| `preparation_ui` | Background plan preparation. |
| `run_ui` | Progress & results board. |
| `run_session` | One execution process and its output. |
| `run_summary_ui` | Run summary. |
| `run_inspector_ui` | Selected-step details. |
| `run_output_ui` | Logs view. |
| `run_test_results_ui` | Tests view. |
| `test_tree_ui` | Test tree rows and timing cells. |
| `workflow_ui` | Workflow browsers; re-exports card and map helpers. |
| `workflow_cards_ui` | Workflow content, dependency rails and tracing. Card chrome, ports and connector painting use commonUtils `ui.card_graph`. |
| `workflow_map_ui` | Map viewport. |
| `workflow_icons` | Platform and service badges. |
| `grouped_workflow_ui` | Dormant nested card browser; kept intentionally. |
| `retained_delivery_ui` | Delivery from a saved run. |
| `launch_ui` | Launch buttons and menus for a run's retained builds. |
| `deployment_commands_ui` | Interactive deployment commands. |
| `storage_ui` | Storage and cleanup. |
| `bulk_cleanup_ui` | Bulk clean up analysis and progress windows. |
| `space_ui` | Disk-space charts. |
| `settings_ui` | Project settings editor. |
| `application_settings_ui` | Manager settings window. |
| `manager_settings_ui` | Accounts, test machines and devices. |
| `accounts_ui` | Protected account references. |
| `project_setup_ui` | Add-project dialog. |
| `tooling_ui` | Project tooling readiness. |
| `diagnostics_ui` | Diagnostics preview and saved reports. |
| `selection_persistence_ui` | Remembered GUI choices. |
| `vm_ui` | Test VM controls. |
