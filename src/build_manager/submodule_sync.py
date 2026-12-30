# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Opt-in update of a checkout's submodules to the branch each follows, before a plan captures it.

Project settings tick submodules (``submodules.<path>.update``) and may name the branch each one
follows (``submodules.<path>.branch``; blank follows the ``.gitmodules`` branch, else the
remote's default branch, else ``main``). Both live in the registration's private settings file.

Before a fresh plan captures the checkout, :func:`preparing` fetches each ticked submodule and
checks out that branch's tip when nothing would be lost, then commits only the moved gitlinks in
the checkout, so the capture, and the plan identity the user reviews, include the update. A
submodule with edits, untracked files or commits the branch lacks, or a pin the checkout already
changes in some other way, is left alone with the reason. Nothing is pushed.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import time

PREFIX = 'submodules.'
SECTION = 'Submodules'
FALLBACK_BRANCH = 'main'
ORIGINS = dict(project='private project settings', default='Manager default')
LOCK_NAME = 'build-manager-submodule-sync.lock'
GIT_TIMEOUT = 60
FETCH_TIMEOUT = 300
LOCK_WAIT = 1800
# Revisions that follow the checkout; any other names a fixed commit the update must not change.
FOLLOWING = ('working-tree', 'HEAD')
BRANCH = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}')
# Repository locations a parent Git process (a hook) can leave in the environment.
GIT_LOCATION = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY',
                'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_COMMON_DIR', 'GIT_PREFIX')


def update_key(path):
    return PREFIX + path + '.update'


def branch_key(path):
    return PREFIX + path + '.branch'


class GitError(RuntimeError):
    pass


def git(folder, *args, timeout=GIT_TIMEOUT, check=True):
    """Run git in ``folder`` without prompts; return stdout stripped, raise GitError on failure."""
    environment = {key: value for key, value in os.environ.items() if key not in GIT_LOCATION}
    environment.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', LC_ALL='C')
    try:
        process = subprocess.run(['git', '-C', str(folder), *args], capture_output=True, text=True,
                                 timeout=timeout, stdin=subprocess.DEVNULL, env=environment)
    except subprocess.TimeoutExpired as error:
        raise GitError(f'git {args[0]} took longer than {timeout} seconds') from error
    except OSError as error:
        raise GitError('git could not start: ' + str(error)) from error
    if check and process.returncode:
        lines = [line for line in (process.stderr or process.stdout).strip().splitlines() if line.strip()]
        text = re.sub(r'^(fatal|error): ', '', lines[-1].strip()) if lines else ''
        raise GitError(text or f'git {args[0]} exited with code {process.returncode}')
    return process.stdout.strip() if check else process


def _ok(folder, *args):
    try:
        return git(folder, *args, check=False).returncode == 0
    except GitError:
        return False


def _commit(folder, revision):
    try:
        return git(folder, 'rev-parse', '--verify', '--quiet', '--end-of-options', revision + '^{commit}')
    except GitError:
        return ''


def declared(root):
    """The submodules ``.gitmodules`` lists: [{path, name, url, branch}], sorted by path."""
    root = Path(root)
    if not (root / '.gitmodules').is_file():
        return []
    try:
        output = git(root, 'config', '--file', '.gitmodules', '--null', '--get-regexp',
                     r'^submodule\..*\.(path|url|branch)$', check=False).stdout
    except GitError:
        return []
    found = {}
    for record in filter(None, output.split('\0')):
        key, _, value = record.partition('\n')
        name, _, field = key[len('submodule.'):].rpartition('.')
        found.setdefault(name, dict(name=name, path='', url='', branch=''))[field] = value.strip()
    rows = [row for row in found.values() if row['path'] and not Path(row['path']).is_absolute()
            and '..' not in Path(row['path']).parts]
    return sorted(rows, key=lambda row: row['path'])


def _initialized(root, path):
    folder = Path(root) / path
    if not (folder / '.git').exists():
        return False
    try:
        return Path(git(folder, 'rev-parse', '--show-toplevel')).resolve() == folder.resolve()
    except GitError:
        return False


def _remote(folder):
    try:
        remotes = git(folder, 'remote').split()
    except GitError:
        return ''
    return 'origin' if 'origin' in remotes else remotes[0] if remotes else ''


def default_branch(root, entry):
    """(branch, where it came from) a submodule follows when its project setting is blank."""
    branch = entry.get('branch', '')
    if branch == '.':
        try:
            branch = git(root, 'symbolic-ref', '--quiet', '--short', 'HEAD')
        except GitError:
            branch = ''
    if branch:
        return branch, '.gitmodules'
    folder = Path(root) / entry['path']
    remote = _remote(folder) if _initialized(root, entry['path']) else ''
    if remote:
        try:
            head = git(folder, 'symbolic-ref', '--quiet', f'refs/remotes/{remote}/HEAD')
        except GitError:
            head = ''
        prefix = f'refs/remotes/{remote}/'
        if head.startswith(prefix):
            return head[len(prefix):], f"{remote}'s default branch"
    return FALLBACK_BRANCH, 'Manager default'


def saved_values(profile):
    from .profiles import load_profile
    values = load_profile(profile) if profile else {}
    return {name: value for name, value in values.items() if name.startswith(PREFIX)}


def choices(root, profile):
    """Each declared submodule's setting.

    [{path, name, url, update, branch, default_branch, default_origin, follows}]: ``branch`` is the
    saved one ('' when blank), ``default_branch`` what blank follows and where that came from, and
    ``follows`` the branch the next update uses.
    """
    saved = saved_values(profile)
    rows = []
    for entry in declared(root):
        path = entry['path']
        update = saved.get(update_key(path))
        branch = saved.get(branch_key(path))
        branch = branch if isinstance(branch, str) else ''
        default, origin = default_branch(root, entry)
        rows.append(dict(path=path, name=entry['name'], url=entry['url'], update=update is True, branch=branch,
                         default_branch=default, default_origin=origin, follows=branch or default))
    return rows


def rows(root, profile):
    """Project settings rows for the Submodules section; {} when the checkout has none."""
    saved = saved_values(profile)
    result = {}
    for row in choices(root, profile):
        path = row['path']
        update, branch = update_key(path), branch_key(path)
        result[update] = dict(
            label='Update ' + path + ' before each plan', kind='bool', value=row['update'],
            description='Before a plan captures this checkout, fetch ' + path + ', move it to the newest commit '
                        'of the branch it follows and commit only that pin here; nothing is pushed. It stays '
                        'put, with the reason in the plan review, when it has edits, untracked files or commits '
                        'that branch lacks, or when the plan builds a fixed revision.')
        result[branch] = dict(
            label='Branch ' + path + ' follows', kind='text', value=row['branch'],
            description='Blank follows ' + row['default_branch'] + ' (' + row['default_origin'] + ').')
        for name, fallback in ((update, False), (branch, '')):
            result[name].update(section=SECTION, origin=ORIGINS['project' if name in saved else 'default'],
                                reset=dict(value=fallback, origin=ORIGINS['default'], overridden=name in saved))
    return result


def check_branch(value):
    if value and (not BRANCH.fullmatch(value) or '..' in value or '//' in value or value.endswith(('/', '.', '.lock'))
                  or '@{' in value):
        raise ValueError('Name the branch as Git does, such as main or release/2.0: ' + value)


def save(root, profile, changes, resets=()):
    """Save ``submodules.*`` changes and resets into the private settings file, beside other values."""
    names = {*changes, *resets}
    if not names:
        return
    allowed = {}
    for entry in declared(root):
        allowed[update_key(entry['path'])], allowed[branch_key(entry['path'])] = False, ''
    if names - set(allowed):
        raise ValueError('Unknown or read-only settings field: ' + ', '.join(sorted(names - set(allowed))))
    for name, value in changes.items():
        if type(value) is not type(allowed[name]):
            raise ValueError(name + (' must be true or false.' if allowed[name] is False else ' must be text.'))
        if allowed[name] == '':
            check_branch(value.strip())
    from .profiles import load_profile, save_json
    path = Path(profile)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Adapters and the other Manager sections write the same file under this lock.
    with path.with_suffix('.lock').open('a') as lock:
        try:
            import fcntl
        except ImportError:
            fcntl = None
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        saved = dict(load_profile(path)) if path.exists() else {}
        for name, value in changes.items():
            value = value.strip() if isinstance(value, str) else value
            if value == allowed[name]:
                saved.pop(name, None)
            else:
                saved[name] = value
        for name in resets:
            saved.pop(name, None)
        save_json(path, dict(schema=1, values=saved))


def configure(root, profile, *, update=(), no_update=(), branches=None, reset_branches=()):
    """Tick or untick submodules by path, set or clear the branch each follows; return choices()."""
    branches = dict(branches or {})
    known = {entry['path'] for entry in declared(root)}
    named = [*update, *no_update, *branches, *reset_branches]
    unknown = sorted({path.rstrip('/') for path in named} - known)
    if unknown:
        raise ValueError('Not a submodule in .gitmodules: ' + ', '.join(unknown)
                         + ('. Submodules: ' + ', '.join(sorted(known)) if known else '. This checkout has none.'))
    for group in ((update, no_update), (branches, reset_branches)):
        both = {path.rstrip('/') for path in group[0]} & {path.rstrip('/') for path in group[1]}
        if both:
            raise ValueError('Choose one change per submodule: ' + ', '.join(sorted(both)))
    changes = {update_key(path.rstrip('/')): True for path in update}
    changes.update({update_key(path.rstrip('/')): False for path in no_update})
    changes.update({branch_key(path.rstrip('/')): value for path, value in branches.items()})
    save(root, profile, changes, [branch_key(path.rstrip('/')) for path in reset_branches])
    return choices(root, profile)


def ticked(root, profile):
    return [row for row in choices(root, profile) if row['update']]


def describe(row):
    """One review line for a submodule's outcome."""
    branch = row.get('remote', 'origin') + '/' + row['branch'] if row.get('branch') else ''
    if row['status'] == 'moved':
        return f"{row['path']}: updated {row['from'][:7]} → {row['to'][:7]} ({branch})"
    if row['status'] == 'current':
        return f"{row['path']}: already at the latest {branch} ({row['to'][:7]})" + (
            ', checked out to match' if row.get('checked_out') else '')
    return f"{row['path']}: not updated: {row['reason']}"


def summary_lines(outcome):
    """Review lines for a plan's submodule update: one per submodule, then the commit made, if any."""
    if not isinstance(outcome, dict) or not outcome.get('submodules'):
        return []
    lines = ['Submodule update: ' + describe(row) for row in outcome['submodules']]
    if outcome.get('commit'):
        lines.append(f"Submodule update: committed {outcome['commit'][:7]} “{outcome['message']}” here, "
                     'not pushed')
    return lines


def commit_message(paths):
    names = [Path(path).name for path in paths]
    shown = names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]
    return 'Update ' + shown + ' to the latest shared version' + ('s' if len(names) > 1 else '')


def _skip(row, reason):
    row = {key: value for key, value in row.items() if key not in ('head', 'staged', 'from', 'to')}
    return dict(row, status='skipped', reason=reason)


def _blocked(root):
    """Why the checkout can't take a commit now, or ''."""
    try:
        if Path(git(root, 'rev-parse', '--show-toplevel')).resolve() != Path(root).resolve():
            return 'the project folder is not the top of its Git checkout'
        directory = Path(git(root, 'rev-parse', '--absolute-git-dir'))
    except GitError as error:
        return 'the project folder is not a Git checkout (' + str(error) + ')'
    if not _commit(root, 'HEAD'):
        return 'the checkout has no commit yet'
    for name, what in (('MERGE_HEAD', 'a merge'), ('CHERRY_PICK_HEAD', 'a cherry-pick'), ('REVERT_HEAD', 'a revert'),
                       ('rebase-merge', 'a rebase'), ('rebase-apply', 'a rebase'), ('BISECT_LOG', 'a bisect')):
        if (directory / name).exists():
            return 'the checkout is in the middle of ' + what
    return ''


def _entries(output, path):
    """[(mode, sha, rest)] for the -z records of ls-files --stage or ls-tree that name exactly path."""
    found = []
    for record in filter(None, output.split('\0')):
        fields, _, name = record.partition('\t')
        if name == path:
            found.append(fields.split())
    return found


def committed_pin(root, path):
    """The gitlink HEAD records for path, or ''."""
    entries = _entries(git(root, 'ls-tree', '-z', 'HEAD', '--', path), path)
    return entries[0][2] if len(entries) == 1 and entries[0][:2] == ['160000', 'commit'] else ''


def _staged_pin(root, path):
    """(sha, problem) of the gitlink the index holds for path."""
    entries = _entries(git(root, 'ls-files', '-z', '--stage', '--', path), path)
    if len(entries) != 1:
        return '', 'its pin has a merge conflict here' if entries else "it is not a submodule in this checkout's index"
    mode, sha, stage = entries[0][:3]
    if mode != '160000' or stage != '0':
        return '', "it is not a submodule in this checkout's index"
    return sha, ''


def _update_nested(folder):
    """Bring a moved submodule's own initialized submodules to its new pins; '' or the failure."""
    if not (Path(folder) / '.gitmodules').is_file():
        return ''
    try:
        git(folder, 'submodule', 'update', '--recursive', '--quiet', timeout=FETCH_TIMEOUT)
    except GitError as error:
        return str(error)
    return ''


def _check(root, entry):
    """Check one ticked submodule and fetch its branch; change nothing. Return its row.

    The row is ``skipped`` with a reason, or ``ready`` with the ``head``, ``staged``, ``from``
    (committed) and ``to`` (branch tip) commits it would move between.
    """
    path, branch = entry['path'], entry['follows']
    folder = Path(root) / path
    row = dict(path=path, branch=branch)
    staged, problem = _staged_pin(root, path)
    if problem:
        return _skip(row, problem)
    committed = committed_pin(root, path)
    if not committed:
        return _skip(row, 'it is not committed in this checkout yet')
    if not _initialized(root, path):
        return _skip(row, 'it is not checked out; run git submodule update --init ' + path)
    remote = _remote(folder)
    if not remote:
        return _skip(row, 'it has no remote to fetch from')
    row['remote'] = remote
    status = git(folder, 'status', '--porcelain', '--untracked-files=normal')
    if status:
        untracked = all(line.startswith('??') for line in status.splitlines())
        return _skip(row, 'it has untracked files' if untracked else 'it has uncommitted edits')
    try:
        check_branch(branch)
    except ValueError:
        return _skip(row, 'it follows ' + repr(branch) + ', which is not a branch name Git accepts')
    try:
        git(folder, 'fetch', '--quiet', '--no-recurse-submodules', remote,
            f'+refs/heads/{branch}:refs/remotes/{remote}/{branch}', timeout=FETCH_TIMEOUT)
    except GitError as error:
        return _skip(row, f'fetching {remote}/{branch} failed: {error}')
    target = _commit(folder, f'refs/remotes/{remote}/{branch}')
    if not target:
        return _skip(row, f'{remote} has no branch {branch}')
    head = _commit(folder, 'HEAD')

    def behind(commit):
        return commit == target or _ok(folder, 'merge-base', '--is-ancestor', commit, target)
    if not behind(head):
        return _skip(row, f'its checked-out {head[:7]} has commits {remote}/{branch} lacks (unpushed work)')
    if staged != committed and not behind(staged):
        return _skip(row, f'this checkout has a staged pin change to {staged[:7]} that is not on {remote}/{branch}')
    if not behind(committed):
        return _skip(row, f'its committed pin {committed[:7]} is not on {remote}/{branch}; '
                          'moving it would drop those commits')
    return dict(row, status='ready', head=head, staged=staged, to=target, **{'from': committed})


def _finish(row, status, **values):
    return dict({key: value for key, value in row.items() if key not in ('head', 'staged')}, status=status, **values)


def sync(root, profile, *, revision='working-tree', cancelled=lambda: False):
    """Update the ticked submodules, commit only their moved pins, and return the outcome.

    Returns None when nothing is ticked, else ``{'revision', 'commit', 'message', 'submodules': [row]}``
    where each row has ``path``, ``branch`` and ``status`` (``moved``, ``current`` or ``skipped``),
    with ``from``/``to`` commits or a ``reason``. Every check and fetch comes first, and cancelling
    stops only then; checkouts and the commit follow. Call it under :func:`checkout_lock`.
    """
    entries = ticked(root, profile)
    if not entries:
        return None
    outcome = dict(revision=revision, commit='', message='', submodules=[])
    base = [dict(path=entry['path'], branch=entry['follows']) for entry in entries]
    if revision not in FOLLOWING:
        outcome['submodules'] = [_skip(row, 'the plan builds the fixed revision ' + revision) for row in base]
        return outcome
    blocked = _blocked(root)
    if blocked:
        outcome['submodules'] = [_skip(row, blocked) for row in base]
        return outcome
    rows = []
    for entry, row in zip(entries, base):
        if cancelled():
            raise ValueError('Plan preparation cancelled.')
        try:
            rows.append(_check(root, entry))
        except GitError as error:
            rows.append(_skip(row, 'Git failed: ' + str(error)))
    if cancelled():
        raise ValueError('Plan preparation cancelled.')
    for index, row in enumerate(rows):
        if row['status'] != 'ready':
            continue
        folder = Path(root) / row['path']
        moved_head = row['head'] != row['to']
        extra = {}
        if moved_head:
            try:
                git(folder, 'checkout', '--quiet', '--detach', row['to'])
            except GitError as error:
                rows[index] = _skip(row, 'checking out ' + row['to'][:7] + ' failed: ' + str(error))
                continue
            nested = _update_nested(folder)
            if nested:
                extra['nested'] = 'its own submodules did not update: ' + nested
        if row['from'] == row['to'] and row['staged'] == row['to']:
            rows[index] = _finish(row, 'current', checked_out=moved_head, **extra)
        else:
            rows[index] = dict(row, status='moved', **extra)
    moved = [row for row in rows if row['status'] == 'moved']
    if moved:
        message = commit_message([row['path'] for row in moved])
        try:
            git(root, 'commit', '--quiet', '-m', message, '--', *[row['path'] for row in moved], timeout=FETCH_TIMEOUT)
            outcome.update(commit=_commit(root, 'HEAD'), message=message)
        except GitError as error:
            failure = str(error)
        else:
            failure = ''
        for index, row in enumerate(rows):
            if row['status'] != 'moved':
                continue
            if not failure and committed_pin(root, row['path']) == row['to']:
                rows[index] = _finish(row, 'moved')
                continue
            reason = ('committing the pin here failed: ' + failure if failure
                      else 'the commit did not record its pin (is it ignored in .gitmodules?)')
            # Leave the checkout as it was: put the submodule back where it stood.
            try:
                git(Path(root) / row['path'], 'checkout', '--quiet', '--detach', row['head'])
                _update_nested(Path(root) / row['path'])
                reason += ', so it was left at ' + row['head'][:7]
            except GitError as undo:
                reason += '; putting it back at ' + row['head'][:7] + ' failed too: ' + str(undo)
            rows[index] = _skip(row, reason)
    outcome['submodules'] = rows
    return outcome


def lock_path(root):
    """This checkout's submodule-update lock file, inside its Git folder."""
    return Path(git(root, 'rev-parse', '--absolute-git-dir')) / LOCK_NAME


@contextmanager
def checkout_lock(path, *, cancelled=lambda: False, wait=LOCK_WAIT):
    """Hold a checkout's submodule-update lock, shared by every Manager process and registry.

    Plans of the same checkout take turns from their update through their capture, so one plan
    never captures while another moves a submodule or commits a pin.
    """
    from commonUtils.persistence.locking import file_lock
    deadline = time.monotonic() + wait
    while True:
        if cancelled():
            raise ValueError('Plan preparation cancelled.')
        with file_lock(path, timeout=.5) as acquired:
            if acquired:
                yield path
                return
        if time.monotonic() >= deadline:
            raise ValueError('Another plan of this checkout is still updating its submodules or capturing '
                             'its source. Prepare again when it finishes.')


@contextmanager
def preparing(root, profile, *, revision='working-tree', cancelled=lambda: False):
    """Update ticked submodules before a plan's capture, holding the lock until the capture ends.

    Yields the outcome for the plan's adapter identity, or None when nothing is ticked (no lock,
    no Git). A plan of a fixed revision yields every ticked submodule as skipped, unlocked.
    """
    entries = ticked(root, profile)
    if not entries:
        yield None
        return
    if revision not in FOLLOWING:
        yield sync(root, profile, revision=revision, cancelled=cancelled)
        return
    try:
        path = lock_path(root)
    except GitError as error:
        path, reason = None, 'the project folder is not a Git checkout (' + str(error) + ')'
    if path is None:
        yield dict(revision=revision, commit='', message='', submodules=[
            _skip(dict(path=row['path'], branch=row['follows']), reason) for row in entries])
        return
    with checkout_lock(path, cancelled=cancelled):
        yield sync(root, profile, revision=revision, cancelled=cancelled)
