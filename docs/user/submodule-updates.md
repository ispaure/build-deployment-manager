# Keep shared submodules current

A project that vendors shared libraries as Git submodules builds each one at the
commit its checkout records for it. To build the newest shared version instead,
tick the submodule in **Project settings**. Before each new plan, the Manager
fetches the submodule, moves it to the newest commit of the branch it follows and
commits only that pin in your checkout. The plan then captures that commit, so
the review and the build include the update. Nothing is pushed: push the commit
with the rest of your work.

Every submodule starts unticked, and the setting belongs to one registered
checkout.

## Turn it on

1. Select the project on **Home** and open **Project settings…**.
2. Open **Builds & signing › Submodules**. Each submodule listed in the
   checkout's `.gitmodules` has two fields.
3. Tick **Update PATH before each plan**.
4. Leave **Branch PATH follows** blank to follow its default branch, or name
   another, such as `release/2.0`. Blank uses the `branch` that `.gitmodules`
   sets for it, else the remote's default branch (`origin/HEAD`), else `main`.
   The field's help names the branch blank follows now.
5. Select **Save**.

From a terminal, use [`settings submodules`](cli.md#maintain-a-checkout-and-its-results):

```sh
build-manager settings submodules --project PROJECT                      # read
build-manager settings submodules --project PROJECT --update vendor/portUtils --update vendor/commonUtils
build-manager settings submodules --project PROJECT --branch vendor/portUtils=release/2.0
build-manager settings submodules --project PROJECT --reset-branch vendor/portUtils
build-manager settings submodules --project PROJECT --no-update vendor/portUtils
```

Each prints the project's submodules: `path`, `update`, the saved `branch` (blank
when it follows its default), `default_branch` and where it came from, and
`follows`, the branch the next update uses.

## What happens before a plan

The update runs when you prepare a new plan from the checkout: **Next: review
plan** (a saved preset included), and `plan`, `journey` and `start` on the
command line. It doesn't run when you run or resume a plan that is already prepared,
because that plan's source is fixed, or when `check-project` prepares plans it
never runs.

For each ticked submodule the Manager:

- fetches the followed branch from the submodule's remote (`origin`, else its first
  remote);
- moves it, when that loses nothing, by checking out the branch tip as a detached
  commit, the way `git submodule update` leaves submodules;
- commits only the moved pins, with the message
  `Update portUtils and commonUtils to the latest shared versions`. Files you
  have staged or edited elsewhere in the checkout stay out of that commit, staged
  or edited as before.

It leaves a submodule where it is, and says why, when:

- the fetch fails, for example offline;
- the submodule has uncommitted edits or untracked files;
- its checked-out commit has commits the branch lacks, such as unpushed work;
- your checkout already changes that pin in another way, such as a staged pin
  that isn't on the branch;
- the checkout is in the middle of a merge, rebase, cherry-pick or bisect;
- the commit fails, for example when a commit hook refuses it. The submodule
  then goes back to the commit it had.

A plan of a named older revision never updates submodules: it builds that
revision as it is. **Latest commit** (`HEAD`) and **Current files** both update
first.

Plans of the same checkout take turns while one updates and captures, so two
plans prepared at once never see half an update. The second waits up to 30
minutes, then asks you to prepare again.

## See what happened

**Review plan** lists one **Submodule update** line per ticked submodule under
the source: updated from one commit to another, already at the latest, or not
updated and why, then the commit made, if any. The run window's **Progress &
results** shows the same lines under the outcome, for a running run and for a
saved one opened from History. `plan`, `journey` and `start`
print the same lines on stderr and return them under `submodule_sync` in their
JSON:

```json
{"submodule_sync": {"revision": "working-tree", "commit": "4f1c…", "message": "Update portUtils to the latest shared version",
  "submodules": [{"path": "vendor/portUtils", "branch": "main", "remote": "origin", "status": "moved", "from": "9a2e…", "to": "c71b…"}]}}
```

`status` is `moved`, `current` or `skipped`; a skipped one has a `reason`.

The commit stays in your checkout even if you close the review without running
the plan, or preparing fails after the update. To undo it, reset that commit as you would any other local commit.

[User guide](user.md)
