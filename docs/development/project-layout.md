# Project layout

Every project the Manager builds uses the same top-level folders
([`build-manager init`](adding-a-project.md) creates them), so steps,
captures, cleanup and checks find things in the same places. `check-project`
compares a checkout with this layout and warns where it differs; with
`--strict` the warnings fail.

| Folder | Holds | In Git |
| --- | --- | --- |
| `manager/` | Build, packaging and delivery steps the Manager runs | Yes |
| `src/` | The project's own code; Python as `src/<package>` | Yes |
| `tests/` | The project's tests | Yes |
| `docs/` | Documentation | Yes |
| `vendor/` | Shared libraries kept as submodules or copies, such as `vendor/commonUtils` | Yes |
| `local/` | Private files for this machine, such as settings or local signing material | No, ignored |
| `tmp/` | Scratch: runs (`tmp/build-manager/`), caches, evidence | No, ignored |

A project that uses several languages can split `src/` into `src/python/`,
`src/swift/` and so on. A project environment such as `.venv/` stays at the
root and is ignored. Secrets never live in the repository: settings hold
protected references, and `local/` holds what must stay on this machine.
`local/` can be a symlink to a folder kept elsewhere, such as a backed-up one.

## Upstream code

A port or fork that keeps an upstream codebase as it is names its folders and
root files in `build-project.json`:

```json
{ "layout": { "upstream": ["engine", "third_party", "BUILD.md"] } }
```

The layout check leaves those paths alone, steps may run scripts from them,
and source coverage doesn't count them as uncovered, so they need no entry in
`commands.excluded`.

An upstream folder may have a standard name: a port whose upstream keeps its
code in `src/` and its tests and docs in `tests/` and `docs/` lists them, and
the checks skip them. Files the port adds inside an upstream folder are
expected and aren't flagged. Only `manager/`, `vendor/`, `local/` and `tmp/`
are always the project's own and can't be listed.

## Packages shipped at the root

Some projects must ship their package at the archive root, such as an add-on
whose `__init__.py` and subpackages sit at the top. Such a project says so,
and names where it keeps commonUtils when it ships it inside its package:

```json
{ "layout": { "package_root": ".", "commonutils": "Lib/commonUtils" } }
```

`package_root` (only `"."`) exempts root packages from the `src/` rule and
nothing else: a `Python/` folder is still reported. `commonutils` replaces
`vendor/commonUtils` as the expected location, and the checks skip that
folder as they skip `vendor/`.

## What check-project reports

| Finding | Fix |
| --- | --- |
| `tmp/` or `local/` not ignored | Add `/tmp` and `/local` to `.gitignore`. Without a trailing slash they also match a folder kept elsewhere through a symlink. |
| Files tracked under `tmp/` or `local/` | Remove them from Git. |
| Untracked or ignored folders at the root | Move scratch to `tmp/` and machine files to `local/`. |
| Tool caches at the root, such as `.pytest_cache` | Delete them; runs keep caches under `tmp/caches/`. |
| Build or delivery steps that run scripts outside `manager/` | Move the script to `manager/`. Test and smoke steps may run `src/` and `tests/`. |
| Files named like credentials (`*.p8`, `*.mobileprovision`, `.env` …) | Move them out of the repository; they're named, never read. |
| commonUtils outside `vendor/commonUtils` | Move the submodule or copy, or name its place in `layout.commonutils`. |
| Python packages at the root or in `Python/` | Move them to `src/<package>`, or to `manager/` for build steps, unless the package ships at the root (`layout.package_root`). |
| Tests that read `.git`, `.gitignore` or `.gitattributes`, or call `git check-ignore` | See [captured runs](#tests-in-captured-runs). |
| `commands.source` lists `.gitignore`, `.gitattributes` or `.gitmodules` | Remove them: no step should need them. |

The check reads Git's file lists and the root folder only. It never opens a
project file except tracked test sources, which it parses for the reads above.
It flags a Git file joined onto the checkout's root (`__file__`, the working
folder, a constant such as `ROOT` or `PROJECT_ROOT`, or a path derived from
one) and a `git check-ignore` run there. A fixture repository a test builds in
a temporary folder isn't flagged, so name its paths plainly.

## Tests in captured runs

A run tests a capture of `commands.source` under the project's
`tmp/build-manager/`, not the checkout. Two things follow:

- Files outside `commands.source` aren't there. A capture never holds `.git`,
  and holds `.gitignore`, `.gitattributes` or `.gitmodules` only when
  `commands.source` lists them. No step should need them, so a test that
  reads them depends on a listing it shouldn't need: drop them from the source
  list and keep such repository checks out of the run's suites.
- Inside `tmp/`, which the project ignores, `git check-ignore` reports every
  path as ignored, so a test of ignore rules passes without checking anything.

Keep such repository checks out of the run's suites, or skip them when the
file is absent and list the skip in `expected_skips`.

## Files read from the checkout

Steps that read tracked files from the live checkout through `{project}`,
rather than from the capture, list them so source coverage doesn't report them:

```json
{ "commands": { "project_inputs": ["assets", "docs"] } }
```

They aren't captured, so a run sees them as they are when the step reads them.

## Tool caches

Every step gets `PYTHONPYCACHEPREFIX`, `RUFF_CACHE_DIR`, `MYPY_CACHE_DIR` and a
pytest `cache_dir` in `PYTEST_ADDOPTS`, all under the project's `tmp/caches/`,
so tools don't write caches into source folders. A value the step sets itself
wins.
