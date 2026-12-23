# Repository instructions

Work on the current branch unless isolation is necessary. Preserve unrelated edits.
The manager owns generic execution, registration, settings mechanics, workflows,
transports and retention mechanisms. Projects own adapters, suites, source snapshots,
release policy, destinations and storage policy. commonUtils owns shared APIs.
Use Python as a source root, never as an import namespace. Keep headless imports
free of Qt and project modules. Keep project interpreters and dependencies isolated.
Use the pinned real Python/commonUtils submodule; never discover sibling checkouts.

Documentation lives in the root docs wiki, starting at docs/docs.md.
User setup and workflows belong in docs/user/; architecture, adapter contracts
and validation belong in docs/development/. Each folder
has a same-named landing linking every child. Every page begins with an H1.
Save new Manager repository test evidence under ignored `tmp/evidence/<run-id>/`
and other repository-local scratch under `tmp/scratch/`; `tmp/build-manager/` is
Manager-owned (see docs/development/project-integration.md#checkout-folder-layout). Keep raw evidence outside public
documentation. Resolve historical receipts from their recorded paths. Project
adapters own storage policy for their checkouts.

Preserve the dormant nested workflow-card browser in
Python/build_manager/grouped_workflow_ui.py and its supporting grouping/map code
and tests. It is intentionally unhooked from Review plan and Progress & results
pending a separate UX review and possible improved reintroduction. Do not delete
it as unused code or reconnect it without an explicit user request. Both stages
use ReviewPlanView with nested_navigation=False: card selection updates the
persistent side pane without navigating into more cards.

Validate actual changed contracts; distinguish portable tests from native acceptance.
Keep credentials as protected references. Do not access held VMs, mutate personal
devices, publish, push or dispatch without explicit applicable authorization.

## commonUtils

- `Python/commonUtils` is the shared commonUtils library. Many projects vendor it and it names none
  of them. When you change it, keep this project, its game and every other consumer out
  of its code, comments, tests, fixtures, docs, commit messages and branch names: describe
  the behaviour instead, and keep this project's options, keys and wording here. Follow
  commonUtils' own `AGENTS.md`.
