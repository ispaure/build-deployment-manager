# Contribute a change

Start from a checkout with the [locked environment](../user/setup.md). Work on
the current branch unless the change needs isolation, and keep unrelated edits
intact.

## Before you commit

1. Lint with the pinned tool. It runs without adding anything to the locked environment.

   ```sh
   cd Python && uvx ruff@0.14.0 check build_manager tests
   ```

   The rules live in `Python/pyproject.toml`. They cover correctness
   (unused names, loop closures, undefined names) rather than formatting.

2. Run the contract modules that own the change, then the full suite. See [validation](validation.md) for which modules to start with.

   ```sh
   .venv/bin/python -m build_manager.contracts test_cli test_executor
   .venv/bin/python -m build_manager.contracts --jobs 8
   ```

3. Update the documentation the change affects. A new module needs a row in the [module map](module-map.md); `test_module_map.py` checks this.

## Write the commit

- Use a short imperative subject that says what changed for a reader, for example "Route workflow connectors through nearby free space".
- Keep one coherent change per commit. Generated caches, `tmp/` and `VM/` stay out of Git.
- Never commit credentials. Settings hold protected references only; see [settings and migration](migration.md).

## Bump the commonUtils pin

`Python/commonUtils` is a submodule pinned to an exact commit. Shared APIs
change in commonUtils first, then the Manager moves its pin.

1. Commit and push the change in the commonUtils repository.
2. In this checkout, move the submodule to that commit.

   ```sh
   git -C Python/commonUtils fetch
   git -C Python/commonUtils checkout COMMIT
   ```

3. Run the full contract suite against the new pin.
4. Commit the pin on its own, naming the commit and what it brings, for example "Pin commonUtils 401994e for shared Markdown property editing and styling".

Projects keep their own commonUtils pin in their own interpreter. A Manager
pin bump never changes a project's dependency.

## Keep these boundaries

- Headless modules never import Qt or project code; `test_manager_diagnostics.py` enforces this. See the [module map](module-map.md) for which modules are headless.
- The dormant nested card browser in `grouped_workflow_ui.py` is intentionally unhooked. Keep it and its tests.
- Root `Scripts/` names and paths are preserved for callers outside this repository.

[Developer guide](development.md)
