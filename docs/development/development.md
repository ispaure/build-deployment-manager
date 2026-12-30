# Develop Build Deployment Manager

Install the Manager's locked environment from a Git checkout using [setup](../user/setup.md).
Keep `src/` as a source root and import `build_manager` directly. Use the real
pinned `vendor/commonUtils` submodule. A project's adapter runs in that project's
interpreter, with its own dependencies.

## Follow the code that owns the change

| Goal | Guide |
| --- | --- |
| Understand what happens between Choose work and a saved result | [Architecture](architecture.md) |
| Find the module that owns a behaviour | [Module map](module-map.md) |
| Lint, test, commit or bump the commonUtils pin | [Contributing](contributing.md) |
| See known maintenance and performance follow-ups | [Maintenance audit](maintenance-audit.md) |
| Add a simple command project, settings fields or a guest workload | [Project integration](project-integration.md) |
| Start a new project with `build-manager init` | [Adding a project](adding-a-project.md) |
| Lay out a project's folders the way check-project expects | [Project layout](project-layout.md) |
| Connect an adapter or add an optional action | [Adapter contract](adapters.md) |
| Plan coordinated checks, packages and delivery | [Journey contract](journey-contract.md) |
| Call the headless engine from Python | [Automation API](automation-api.md) |
| Extend a provider or an external outcome reconciler | [Provider boundaries](providers.md) |
| Decide when steps can overlap or run cleanup | [Scheduling](scheduling.md) |
| Change inventory, cleanup or run retirement | [Storage management](storage-management.md) |
| Change private settings or preserve old data | [Settings and migration](migration.md) |
| Change the submodule update that runs before a plan | [Submodule updates](submodule-updates.md) |
| Change error presentation or shareable evidence | [Failure diagnostics](failure-diagnostics.md) |
| Trace a Logistics request or check its local SDK | [Logistics integration](logistics-integration.md) |

## Work with project tests

| Goal | Guide |
| --- | --- |
| Register and run an example test suite | [Add project tests](adding-project-tests.md) |
| Declare suites, run gates and case evidence | [Test organization](test-organization.md) |
| Discover staged tests and declared dependencies | [Test manifests](test-manifests.md) |
| Choose portable or native checks for a change | [Validation](validation.md) |

## Run a harmless plan before changing an adapter

Run this with `.venv/bin/python` from this checkout. On Windows use
`.venv\Scripts\python.exe`. The command runs one local Python step and saves
its result in a disposable directory.

```python
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from build_manager import Executor, Phase, Plan

with TemporaryDirectory() as temporary:
    root = Path(temporary)
    plan = Plan(
        project="Example",
        operation="Check",
        source={"description": "disposable example"},
        phases=(Phase("hello", (sys.executable, "-c", "print('hello')"),
                      str(root), timeout=30),),
        workspace=str(root / "workspace"),
    )
    result = Executor(resource_directory=root / "resources").run(plan, root / "result")
    assert result["status"] == "passed"
    assert result["phases"][0]["exit_code"] == 0
```

A `result.json` and step log are available inside the temporary scope.
To exercise registration, preparation and JUnit end to end, follow
[Add project tests](adding-project-tests.md).

## Update documentation with the change

- Update the [user guide](../user/user.md) for changes to UI actions, prerequisites or recovery decisions. Include the visible label and the outcome the reader should expect.
- Update the owning developer reference when a field, invariant, compatibility rule or test requirement changes. Link to that reference from other guides.
- Begin pages with an H1 and link new pages from the folder landing. Keep raw logs, screenshots and per-attempt output under ignored `tmp/evidence/<run-id>/`. Document the verified scope and where to find the evidence.
- Organize around reader tasks and keep reference facts in one place. [Diátaxis](https://diataxis.fr/start-here/), [Google's procedure guide](https://developers.google.com/style/procedures), [Google's documentation maintenance guidance](https://google.github.io/styleguide/docguide/best_practices.html)

[Documentation home](../docs.md)
