# Connect a project's tests to the Manager

Use the example adapter to run two unittest cases, then apply the same
contracts to your project. Start from the Manager checkout with its
[locked environment](../user/setup.md). The commands below use macOS/Linux
paths. On Windows use each environment's `.venv\Scripts\python.exe` and
the corresponding PowerShell file commands.

## Prepare a disposable project

The fixture in `Python/tests/fixtures/testing_project/` includes a
`build-project.json` descriptor, a `build-tests.json` manifest, a bridge and
one test file. Copy it into a fresh ignored evidence directory. A private
`.pth` file lets this disposable interpreter import the reviewed Manager
and its pinned commonUtils from the explicit `Python/` source root.

```sh
mkdir -p tmp/test-results/onboarding
cp -R Python/tests/fixtures/testing_project tmp/test-results/onboarding/project
.venv/bin/python -m venv --without-pip tmp/test-results/onboarding/project/.venv
tmp/test-results/onboarding/project/.venv/bin/python -c '
import site
from pathlib import Path

site_dir = Path(site.getsitepackages()[-1])
source_root = Path("Python").resolve()
(site_dir / "reviewed-manager.pth").write_text(str(source_root) + "\n", encoding="utf-8")
'
(cd tmp/test-results/onboarding/project && .venv/bin/python -m unittest discover -s tests -v)
```

Use a different run ID if `onboarding/project` already exists. Both standalone
cases should pass before testing the Manager integration.

## Register, review and run

Use a private registry for this exercise. Review the fixture's bridge before
registering it, because registration authorizes its code to run.

```sh
BM=.venv/bin/build-manager
EXAMPLE=tmp/test-results/onboarding
"$BM" --registry "$EXAMPLE/registry" add "$EXAMPLE/project"
"$BM" --registry "$EXAMPLE/registry" capabilities
"$BM" --registry "$EXAMPLE/registry" plan --operation Test --target host \
  --backend Local --suite labels --output "$EXAMPLE/plan.json"
"$BM" show-plan "$EXAMPLE/plan.json"
"$BM" --registry "$EXAMPLE/registry" run "$EXAMPLE/plan.json" --output "$EXAMPLE/run"
"$BM" status "$EXAMPLE/run" --full
```

Expect one `labels` phase, one declared `test_labels.py` file and two
passing cases in the saved result. The fixture copies declared inputs to
its own `test-results/` workspace before running. Use a fresh output
directory for another attempt.

To see a failure, change the blank-label expected value in the disposable
copy, prepare a fresh plan and choose a new run directory. Inspect the failed
assertion and retained JUnit report. To try the GUI, register the same fixture
in the app, choose **Project operation → Test** with **host / Local** and select
**Display-name unit tests**. Remove the app registration when finished.

## Apply the pattern

| What you want the Manager to show | What to provide |
| --- | --- |
| Suite choices | Declare applicable `test_suites` in `build-project.json` and implement exact selection in the adapter. |
| Executable checks | Create phases from [test manifests](test-manifests.md) or existing project runners. Bind prerequisites and the captured source. |
| Planned test files | Supply `Phase.test_files` from the selected source and suite. |
| Actual cases and timings | Declare unique JUnit artifacts and emit structured evidence on failure as well as success. |
| Live progress | Opt into the producer in [test organization](test-organization.md). The final JUnit is authoritative. |
| Native acceptance and delivery gates | Declare required cases, platforms, skip policy, cleanup and exact dependencies. See the [journey contract](journey-contract.md). |

Keep project runners in their own interpreters. For mixed frameworks,
resolve the manifest suites then build commands for their respective runners.
An ordinary test within an existing suite usually needs no new descriptor
entry. Treat an empty or inappropriate suite as a failed check.

Run `test_example_project.py` through [validation](validation.md) to check
registration, source capture, exact suite selection and real JUnit reporting.

[Developer guide](development.md)
