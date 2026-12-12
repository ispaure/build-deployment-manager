# Maintenance audit

Audit of December 11, 2026, covering readability, maintenance,
documentation, performance and resource optimization. Each item is marked
**Done** when it landed with the audit, or **Open** with the reason it was
left for a separate, reviewed change. Remove or update rows as follow-ups land.

Baseline: 147 modules (61k lines with tests), 1,272 contract tests, all passing.
Lint baseline: 1,453 ruff findings across the selected rule families, mostly
style. The pinned rules now pass cleanly.

## Readability

| # | Action | Status |
| --- | --- | --- |
| R1 | Remove 49 unused imports and dead locals found by lint. | Done |
| R2 | Declare `workflow_ui` re-exports in `__all__`, so retained imports read as intentional. | Done |
| R3 | Split `executor.stop_process` into `_stop_windows_tree` and `_stop_posix_group` instead of four interleaved `os.name` checks. | Done |
| R4 | Lift the corridor cost closure out of the routing loop into `workflow_graph._corridor_cost`. | Done |
| R5 | Rename or drop unused loop variables in five places. | Done |
| R6 | Use `itertools.pairwise` for the column successor map. | Done |
| R7 | Remove a dead interpreter lookup from the app's setup refresh. | Done |
| R8 | Bind the loop value in `command_journey`'s `needed` lambda explicitly. | Done |
| R9 | Name and compile the credential patterns in `credentials.py`. | Done |
| R10 | Replace a call in a default argument with a module constant in `project_space`. | Done |
| R11 | Split the contract runner into small helpers with a usage docstring. | Done |
| R12 | Break up the longest constructors and loops: `ui.py` panel `__init__` (344 lines), `configuration_ui` (295), `executor.run_phase` (269) and `_run_locked` (238). | Open: high regression risk; each needs its own change with focused UI or executor coverage. |
| R13 | Shorten the 567 lines over 120 characters (`ui.py` 49, `executor.py` 27, `cli.py` 25). | Open: mechanical churn across hot files; best done alongside R12. |

## Maintenance

| # | Action | Status |
| --- | --- | --- |
| M1 | Pin lint rules in `Python/pyproject.toml`, runnable with `uvx ruff@0.14.0` without changing `uv.lock`. | Done |
| M2 | Replace six copies of the identifier regex with `identifiers.py`. | Done |
| M3 | Drop the duplicate file hasher in `device_install` for commonUtils `file_sha256`. | Done |
| M4 | Point test patches at the module that actually uses the symbol (`presets_ui.QInputDialog`, `subprocess.Popen`), so removing unused imports cannot break them. | Done |
| M5 | Let the contract runner select named modules and reject unknown names. | Done |
| M6 | Print a final runner summary with elapsed time and failed modules. | Done |
| M7 | Cover the runner's parallel and selection behaviour in `test_contract_runner.py`. | Done |
| M8 | Enforce module map coverage with `test_module_map.py`. | Done |
| M9 | Add regression tests for the run-summary cache, the staging envelope and the identifier grammar. | Done |
| M10 | Document the commit conventions and the commonUtils pin bump in [contributing](contributing.md). | Done |
| M11 | Configure lint so loop-closure, unused-variable and loop-variable rules apply to the package but not to test fixtures, which use these patterns deliberately. | Done |
| M12 | Keep `timezone.utc` instead of rewriting to `datetime.UTC`. Modules can load in project interpreters, which may predate Python 3.11. | Done (rewrite rejected) |
| M13 | Remove untracked local build output (`Python/build/`, `*.egg-info`). | Open: ignored local files on the maintainer's machine; not removed automatically. |

## Documentation

| # | Action | Status |
| --- | --- | --- |
| D1 | Add a complete, test-enforced [module map](module-map.md) that says which modules are Qt. | Done |
| D2 | Add a [contributing](contributing.md) guide. | Done |
| D3 | Add a user [glossary](../user/glossary.md) for terms such as hold, lease, gate and receipt. | Done |
| D4 | Add a troubleshooting index to the [documentation home](../docs.md). | Done |
| D5 | Give the README prerequisites, a quick start, the repository layout and the license. | Done |
| D6 | Document lint, runner selection and `--jobs` in [validation](validation.md), and say where historical receipt paths are relative to. | Done |
| D7 | Document `--pattern`, `--release-tag` and the history limit, and correct the exit-code table in the [CLI](../user/cli.md) reference. | Done |
| D8 | Give `select`, `remove`, `locate`, `--pattern` and `--release-tag` `--help` text. | Done |
| D9 | Update the first check and setup steps for Home, **+** and **New run…**. | Done |
| D10 | Correct the results views in the [guided UI](../user/guided-ui.md): Technical evidence is in Summary, and the cards are the List/Map pane. | Done |
| D11 | Add the six missing `ManagerAPI` entries to the [automation API](automation-api.md). | Done |
| D12 | Add docstrings to `Phase`, `Plan`, `Executor` and the undocumented `ManagerAPI` methods. | Done |
| D13 | Link the module map from [architecture](architecture.md) to define which modules are headless. | Done |
| D14 | Add docstrings to the remaining public headless functions. 496 of 743 lack one; the worst are `vm`, `bridge`, `guest_workload`, `parallels` and `registry`. | Open: large, best done per module as each is touched. |
| D15 | Decide whether `Scripts/AGENTS.md` should keep protecting a folder that holds no scripts. | Open: owner decision; scripts may be called from outside the repository. |

## Performance

Runtime costs during runs, review and Home refreshes.

| # | Action | Status |
| --- | --- | --- |
| P1 | Save the run report once per admitted phase instead of twice. Each save re-redacts and fsyncs the whole report: about 0.3 s for a run with 20k test cases. | Done |
| P2 | Cache parsed saved-run summaries by stat signature. Home re-lists every project's runs every 10 s while a run is live. | Done |
| P3 | Cache tinted workflow-card icons per widget instead of re-rendering the SVGs on every paint. | Done |
| P4 | Sync the test tree in linear time: check the row in place before searching with `indexOfChild`. | Done |
| P5 | Skip stylesheet re-application (a subtree re-polish) when unchanged: run attention line, summary badge, approval badges. | Done |
| P6 | Create the review step-row icons once and set them only when they change. | Done |
| P7 | Cache Home status dots per colour. | Done |
| P8 | Back off resource-slot waits from 50 ms to 500 ms. Each probe takes the configuration lock and reads profiles. | Done |
| P9 | Compare excluded paths as strings in the disk-space walk: 0.23 s down to 0.15 s on this checkout. | Done |
| P10 | Replace an O(n²) lookup in the storage cleanup preview with a dictionary. | Done |
| P11 | Serialize a plan once when saving it, not three times. | Done |
| P12 | Stop refreshing hidden run views every second, and stop resyncing every test row each tick: the change signature includes live seconds (`run_ui.tick`, `test_tree_ui.update_test_children`). | Open: needs show-event catch-up and careful live-update tests. |
| P13 | Refit the workflow map only on reset, scope change or resize, not on every fact update (`workflow_ui.set_facts`). | Open: layout tests cover fitting; needs its own change. |
| P14 | Replace the app-wide Python event filters (`FontRefresh`, `PaletteRefresh`) and `GripStyle.pixelMetric` with signals and stylesheet rules. | Open: affects theme switching on every platform; needs native checks. |
| P15 | Avoid re-hashing retained artifacts on every storage listing and repeatedly across admission and review; walk each run folder once in `test_storage.inspect`. | Open: security-relevant verification paths; memoize per operation in a reviewed change. |
| P16 | Batch tree inserts (`addTopLevelItems`) and log appends; replace 16-50 ms result-polling timers with signals. | Open: moderate gains, broad UI surface. |
| P17 | Batch line handling in `deployment_commands_ui`. | Rejected: the confirmation dialog runs a nested event loop that re-enters output handling, so batching would reorder output. |

## Optimization

Startup, memory and tooling costs.

| # | Action | Status |
| --- | --- | --- |
| O1 | Load `Phase`, `Plan`, `Executor` and the `models`/`executor` submodule attributes lazily from the package (PEP 562). Import time: `run_relay` 44 → 9 ms, `adapter_sdk` 41 → 18 ms, `device_install` 48 → 27 ms. | Done |
| O2 | Run contract modules in parallel with `--jobs N`. On this Mac, the full suite took 3 min 29 s one module at a time and 32 s with `--jobs 8`. | Done |
| O3 | Hash untracked files in 1 MiB chunks for the source fingerprint, instead of reading each whole file. | Done |
| O4 | Build the Parallels staging envelope with one bytes join. It is byte-identical and avoids two full-size text copies of the encoded archive. | Done |
| O5 | Compile the credential patterns once. | Done |
| O6 | Delete the Choose-work facts poll timer after use instead of leaking one per read. | Done |
| O7 | Compile the identifier grammar once in a leaf module. | Done |
| O8 | Bound the run-summary cache (4,096 entries). | Done |
| O9 | Let targeted validation run only named modules. | Done |
| O10 | Remove an unused interpreter lookup from every setup refresh. | Done |
| O11 | Memoize the `ps` capability probe that precedes every adapter call (about 23 ms), and slow the 20 ms teardown polling. | Open: changes fail-closed behaviour that tests exercise per call. |
| O12 | Back off `run_relay` and cancellation polling (50 ms) while idle, and flush executor logs per batch. | Open: affects live-output latency; needs measurement. |
| O13 | Precompile `LineRedactor` patterns. | Open: owned by commonUtils; change it there, then bump the pin. |
| O14 | Hash artifacts while copying them into the evidence cache, instead of copying and then re-reading. | Open: touches receipt verification; needs a focused change. |

[Developer guide](development.md)
