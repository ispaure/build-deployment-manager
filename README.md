# Build Deployment Manager

Run checks, build artifacts and review delivery for trusted project checkouts.
Each project defines its own commands, suites and release rules. The Manager
supervises execution and keeps the results.

It runs on macOS, Linux and Windows as a desktop app (`build-manager-gui`) and
a JSON command-line interface (`build-manager`).

## Quick start

You need Git, Python 3.12.2 and [uv](https://docs.astral.sh/uv/).

```sh
git submodule update --init --recursive
UV_PROJECT_ENVIRONMENT="$PWD/.venv" uv sync --project Python --locked --python 3.12.2
.venv/bin/python -m build_manager.cli --help
```

Then open the launcher for your system (`LaunchBuildManager_MAC.command`,
`LaunchBuildManager_LINUX.sh` or `LaunchBuildManager_WIN.bat`). Windows
setup and troubleshooting are in [setup](docs/user/setup.md).

## Guides

- [Set up the desktop app or CLI](docs/user/setup.md)
- [Run your first check](docs/user/user.md)
- [Script a run from the terminal](docs/user/cli.md)
- [Work with Logistics](docs/user/logistics.md)
- [Develop or integrate a project](docs/development/development.md)
- [Contribute: lint, test and commit](docs/development/contributing.md)

The [documentation wiki](docs/docs.md) is also available from **?** in the app.

## Repository layout

| Path | Contents |
| --- | --- |
| `Python/build_manager/` | The Manager package; see the [module map](docs/development/module-map.md). |
| `Python/tests/` | Contract tests, run with `.venv/bin/python -m build_manager.contracts`. |
| `Python/commonUtils/` | Pinned shared-library submodule. |
| `docs/` | User and developer documentation. |
| `Scripts/` | Root scripts kept at stable paths for outside callers. |
| `LaunchBuildManager_*` | Desktop launchers for each system. |
| `VM/`, `tmp/` | Local test machines and scratch. Both are ignored by Git. |

## License

MIT. See [LICENSE](LICENSE).
