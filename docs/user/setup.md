# Set up and launch the Manager

Start in the build-deployment-manager Git checkout, where the launchers live.
You need Git, Python 3.12.2 and uv. The GUI needs a desktop session on macOS,
Linux or Windows. Android and iOS are project targets. Keep each project's
interpreter and toolchain in its own environment.

## Install the locked environment

1. Initialize the pinned commonUtils submodule. In an existing checkout, preserve local submodule edits before running this.

   ```sh
   git submodule update --init --recursive
   ```

2. Install into the checkout's root `.venv`. Use the following environment assignment on macOS or Linux.

   ```sh
   UV_PROJECT_ENVIRONMENT="$PWD/.venv" uv sync --project Python --locked --python 3.12.2
   ```

   Set the environment variable separately in Windows PowerShell.

   ```powershell
   $env:UV_PROJECT_ENVIRONMENT = "$PWD/.venv"
   uv sync --project Python --locked --python 3.12.2
   ```

3. Check the installed CLI. On Windows replace `.venv/bin/python` with `.venv\Scripts\python.exe`. Expect a list of commands.

   ```sh
   .venv/bin/python -m build_manager.cli --help
   ```

## Open the desktop app

| Host | Launcher in the checkout root |
| --- | --- |
| macOS | Open `LaunchBuildManager_MAC.command`. |
| Linux | Run `bash LaunchBuildManager_LINUX.sh`. |
| Windows | Open `LaunchBuildManager_WIN.bat`. |

On **Home**, use **Add project…** (or **+** beside the project search). An
empty run tab offers **Add your first project…** instead. Choose a checkout
containing `build-project.json` and inspect the preview before adding. Adding
authorizes the adapter to run in its declared interpreter. Follow the project's
setup instructions if its interpreter is missing. Use the [user guide](user.md)
for a first check.

## Check or repair project tooling

If **Project settings… → Project tooling…** is available, check the project's interpreters
and installed tooling there. **Update project tooling…** asks the project to
repair its own environments to its declared pin. Wait for any reported active
environment lease to finish before retrying.

```sh
build-manager tooling --project PROJECT
build-manager tooling --project PROJECT --update --confirm
```

The first command checks readiness and can run before the normal adapter
imports. The second authorizes the project's dependency repair. For a project
without this feature, follow its own setup guide.

## Fix a setup problem

| Problem | Check |
| --- | --- |
| Missing commonUtils or launcher | Initialize the recorded submodule under `Python/commonUtils`. |
| CLI import fails | Use the installed `.venv` from this checkout and rerun locked setup if needed. |
| Project interpreter is missing | Use the checkout's own setup or supported tooling repair. |
| Selected backend is unavailable | Check the [host capabilities](hosts.md) and the project's reported prerequisites. |
| Moving a project | Use **More → Locate moved checkout…** so the existing registration and settings follow it. |

See [configuration files](configuration-files.md) to back up the Manager, or
[project integration](../development/project-integration.md) to register a
repository that has its own commands but no adapter yet.

[User guide](user.md)
