# Glossary

Terms used across the app and these guides. Developer-facing contracts for
each term are linked from the [developer guide](../development/development.md).

| Term | Meaning |
| --- | --- |
| **Adapter** | The project's own code that tells the Manager what it can do. It runs in the project's interpreter, never inside the Manager. |
| **Backend** | Where a step runs, such as Local, a dedicated test machine or a hosted runner. Separate from the target platform. |
| **Checkout** | A project's Git working copy on this computer. |
| **Descriptor** | The project's `build-project.json`, read when you add or inspect a project. Reading it never runs project code. |
| **Effect** | What a step or plan does, such as inspect, test, build, upload, deploy or dispatch. Plans with an external effect need confirmation before they start. |
| **Evidence** | What a run saves: its plan, `result.json`, step logs, test reports and artifacts. |
| **Gate** | A rule that a step may start only after required prerequisite evidence exists, such as release checks before delivery. |
| **Hold** | Keeps a run's evidence and workspace available while work is pending, such as a delivery awaiting approval. Retiring the run releases its holds. |
| **Journey** | One plan that combines platforms and destinations, such as validating Android and iOS and then delivering to testers. |
| **Lease** | Protects folders in use by an active run from cleanup. |
| **Pin** | Explicitly kept output that cleanup must not remove. |
| **Plan** | The ordered steps prepared for one operation. You review it before starting. |
| **Plan identity** | The plan's SHA-256 digest. Running or resuming refuses a plan that changed after you reviewed it. |
| **Preset** | Saved choices for preparing a fresh plan, kept in the project's Manager registration. Projects do not declare presets. |
| **Receipt** | A saved record of an external operation's outcome, such as an install or upload. |
| **Registration** | The Manager's private record of one checkout. Several checkouts of one project each have their own. |
| **Retire** | Close a saved run: release its holds and stop offering continuation, while keeping the original evidence. |
| **Run** | One execution of a plan, saved in its own results folder. |
| **Step** (phase) | One command in a plan, with its dependencies, timeout and expected artifacts. Cards group related steps. |
| **Suite** | A project-declared set of tests that a check can run. |
| **Unknown outcome** | An external effect, such as an upload, whose result could not be confirmed. Reconcile it before retrying. |

[User guide](user.md)
