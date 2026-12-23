# Adding a project

`build-manager init` lays out a checkout the way the Manager expects (see
[project layout](project-layout.md)) and writes a `build-project.json` that
passes `check-project --strict`. It only writes files that are missing. It
never overwrites a file, runs Git or a project command, or downloads
anything. The one change it makes to an existing file is adding `/tmp/` and
`/local/` to `.gitignore`.

## A Python project

```sh
build-manager init /path/to/project --name "Card Maker" --project-id org.example.cards
```

This creates:

| File | Purpose |
| --- | --- |
| `src/<package>/__init__.py` | The package, named from `--name` or `--package` |
| `tests/run_tests.py` | Runs a test folder and writes the JUnit and JSON reports the test route reads |
| `tests/test_<package>.py` | A first test that imports the package |
| `manager/manager_helpers.py` | Loads the Manager's [shared build helpers](project-integration.md#shared-build-helpers) |
| `build-project.json` | A Check operation, the test route, storage limits and `layout` |
| `build-tests.json` | The test suite the route runs |
| `pyproject.toml` | A minimal project for `uv sync` |
| `docs/docs.md` | The documentation landing page |
| `.gitignore` | Ignores `tmp/`, `local/` and `.venv/` |

Then:

1. Run `uv sync` in the project to create `.venv/` and `uv.lock`. `init` lists
   `uv.lock` in `commands.excluded` until it exists, because steps use the live
   `{project}/.venv`. Move it to `commands.source` if a step packages it.
2. To use commonUtils, add it as a submodule at `vendor/commonUtils`. If
   it's there when `init` runs, `commands.source` lists the parts the build
   helpers load from a project's own copy: `__init__.py`, `LICENSE.md`,
   `filesystem`, `persistence` and `runtime`. Add any other part your code
   imports.
3. Commit, register the project (`build-manager add /path/to/project`) and run
   `build-manager check-project --strict`.

`commands.source` starts with `build-project.json`, which a capture otherwise
leaves out, and `manager`, `src` and `tests`. Add each new top-level file or
folder your steps read, or list it in `commands.excluded`; check-project warns
about tracked files in neither.

## A project built by its own command

```sh
build-manager init /path/to/project --kind command --name Widget --project-id org.example.widget --command npm test
```

This writes the same folders and a `build-project.json` whose Check operation
runs that command, without a Python package or test route. Fill in
`commands.source` before preparing a plan, and add operations as
[project integration](project-integration.md#command-projects) describes.

`build-manager init-project` still writes only a descriptor, for a checkout
that already has its own layout.
