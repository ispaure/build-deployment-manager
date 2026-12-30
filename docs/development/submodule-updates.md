# Submodule updates before a plan

`build_manager.submodule_sync` owns the opt-in update of a checkout's submodules
to the branch each follows, run before a fresh plan captures the checkout. The
[user guide](../user/submodule-updates.md) describes the behaviour; this page is
the contract. The module is headless: it imports neither Qt nor project code,
and it runs only `git`.

## Settings

The Manager owns a **Submodules** section of Project settings, like Apple
signing. Its values live in the registration's private settings file
(`ProjectBridge.settings_profile_path()`, `profile.json`) under the
`submodules.` prefix, one pair per path that the checkout's `.gitmodules` lists:

| Key | Kind | Default | Meaning |
| --- | --- | --- | --- |
| `submodules.<path>.update` | bool | `false` | Update this submodule before each new plan. |
| `submodules.<path>.branch` | text | `''` | The branch it follows; blank follows the default below. |

Saving a default removes the key, as other sections do. Like `apple.*`, these
keys sit beside the project's own values in the same file, so an adapter that
reads `profile.json` itself must ignore keys it doesn't declare. The blank branch
resolves, in order, to the `branch` that `.gitmodules` sets for the submodule
(`.` means the checkout's current branch), the submodule remote's
`refs/remotes/<remote>/HEAD`, then `main`. Nothing is fetched to resolve it.

`ProjectBridge.load_settings()` adds the rows (`submodule_sync.rows`), with
`section: 'Submodules'`, origins and resets. The settings dialog places the
`submodules` prefix on **Builds & signing › Submodules** (`SETTING_SECTIONS`).
`ProjectBridge.save_settings()` takes `submodules.*` changes and resets out
before the adapter's `save_settings`, and writes them with `submodule_sync.save`
under the file's `profile.lock`. Keys for a submodule `.gitmodules` no longer
lists stop being declared, so `settings retire-keys` can retire them.

`ManagerAPI.submodule_settings()` and `build-manager settings submodules` read
and change the section without running project code; see the
[CLI](../user/cli.md#maintain-a-checkout-and-its-results).

## When the update runs

`ProjectBridge.make_plan()` and `make_journey()` enter
`ProjectBridge.submodule_update(revision)`, a context manager around
`submodule_sync.preparing()`, after validating the request and before the
adapter's `plan` or `journey_plan` call, or the Manager-served test route. Every
way of preparing a new plan goes through them: the window's preparation, presets
(`ManagerAPI.prepare_preset`), and the CLI's `plan`, `journey` and `start`.
`check-project` passes `update_submodules=False`, because it prepares plans that
never run. Running, resuming, retrying a device step and retained delivery read
a saved plan or run and never call them.

The update happens on the local checkout before any capture, whatever backend or
host the plan runs on, so a guest or another host receives the updated source.

`preparing()` yields `None` when nothing is ticked: no lock, no Git. Otherwise it
yields the outcome, which the bridge stores in `plan.adapter['submodule_sync']`
beside `moved_submodules`.

## Why the update comes before the identity

A plan's identity is the hash of its data, and the user confirms that identity
after review; `run` and `resume` refuse a plan whose identity changed. Updating at
run time would change the source after the user reviewed it. So the update, and
its commit, happen during preparation, before the adapter captures, and the
outcome is part of the plan data. What the user confirms names the exact
commits moved and the commit made, and the build uses exactly that capture.
The cost is that the local commit exists even if the user never runs the plan;
it is never pushed, and it touches only the gitlinks, so it is undone with an
ordinary reset.

## Revisions

`working-tree` and `HEAD` follow the checkout, so they update first; the commit
becomes the new `HEAD`. Any other revision names a fixed commit: every ticked
submodule is reported `skipped` with "the plan builds the fixed revision …", and
nothing is fetched or locked.

## The update

`sync()` checks every ticked submodule and fetches its branch before it changes
anything; cancellation is honoured only in that phase. For each submodule:

1. The index must hold one stage-0 gitlink for the path, and `HEAD` must record
   one. The submodule must be checked out, with a remote (`origin`, else the
   first one).
2. `git status --porcelain` inside it must be empty: edits and untracked files,
   its own nested submodules included, leave it alone.
3. `git fetch <remote> +refs/heads/<branch>:refs/remotes/<remote>/<branch>`. A
   failure leaves it alone with Git's message.
4. With `target` the fetched tip, each of these must be `target` or an ancestor
   of it: the submodule's checked-out commit (else: unpushed work), the staged
   pin when it differs from the committed one (else: the checkout changes the
   pin another way), and the committed pin (else: moving would drop commits).

The checkout as a whole is skipped when it isn't the top of a Git checkout, has
no commit, or is mid-merge, rebase, cherry-pick, revert or bisect.

Then each ready submodule is checked out at `target` (detached) and its own
initialized submodules updated (`git submodule update --recursive`; a failure
there is recorded as `nested`). A submodule whose committed and staged pins were
already `target` is `current` (`checked_out: true` when it had to be checked
out to match). The others are committed in one commit:

```sh
git commit -m "Update <names> to the latest shared version(s)" -- <moved paths>
```

A pathspec commit takes only those paths from the working tree, so other staged
and edited files stay as they were. The message is exactly that, with the
submodules' folder names; the Manager adds no trailers. The user's hooks run.
If the commit fails, or doesn't record a pin, each moved submodule is checked
out back at its previous commit and reported `skipped` with the reason. Nothing
is ever pushed.

## Outcome

```json
{"revision": "working-tree", "commit": "<new HEAD or ''>", "message": "<commit message or ''>",
 "submodules": [{"path": "vendor/x", "branch": "main", "remote": "origin", "status": "moved", "from": "<sha>", "to": "<sha>"}]}
```

`status` is `moved` (`from` committed pin, `to` new pin), `current` (`to`) or
`skipped` (`reason`). `submodule_sync.summary_lines()` renders one line per
submodule plus the commit; Review adds them to the captured-source summary
(`review_presentation.prepare_review_data`), and the CLI logs them on stderr and
returns the outcome as `submodule_sync` from `plan`, `journey` and `start`.

Because the update commits the pins and checks the submodules out at them, an
adapter's working-tree capture records the new gitlinks and the checked-out
commits agree, so `moved_submodules` stays empty
([adapter contract](adapters.md)).

## Concurrency

`checkout_lock()` holds `<git dir>/build-manager-submodule-sync.lock`, an
advisory lock in the checkout's own Git folder, so every Manager process and
registry that prepares a plan of that checkout shares it. `preparing()` holds it
from the update through the capture, until the adapter's call returns, so a
second plan neither moves a submodule under a capture nor captures half an
update. A waiter polls every half second, honours cancellation, and gives up
after `LOCK_WAIT` (30 minutes) with a request to prepare again. Plans of
projects with nothing ticked never take it.

## Tests

`tests/test_submodule_sync.py` builds real repositories (a bare library
remote, a project that pins it, and the project's own remote) with the user's
Git configuration isolated. It covers moving, already current, checking out to
match, edits, untracked files, unpushed commits, a staged pin off the branch,
unrelated staged and edited files, a failed fetch, the setting off, a fixed
revision, branch resolution, a refused commit, a checkout mid-merge, the lock,
the settings rows, and a command project end to end: the CLI sets and reads the
setting, `check-project` moves nothing, `plan` commits and captures the update,
Review shows it, the build reads the new file, and re-running the plan doesn't
update again.

[Development guide](development.md)
