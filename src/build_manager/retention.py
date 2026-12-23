# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Bounded retention for explicitly owned directories, respecting active leases."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import math
import re
import os
import shutil
import stat
import subprocess
import time

from .locking import workspace_lock
from commonUtils.filesystem.links import is_junction
from commonUtils.filesystem.native_paths import native_path


def linked(path):
    """Both symlinks and Windows junctions redirect ownership boundaries."""
    return path.is_symlink() or is_junction(path)


def nested_clone_reason(git_path):
    """'' when a nested .git directory is a disposable dependency clone, else why it stays.

    Builds under tmp/ fetch dependencies as Git clones and patch them in place, so a
    modified working tree is expected there. Such a clone goes with its tree only when
    every commit it holds is reachable from a remote-tracking branch or tag and it has
    no stash: nothing exists only in it. A .git file links a worktree of another
    repository and always stays, as does anything Git cannot read. Callers still
    refuse a tree that is itself a checkout.
    """
    git_path = Path(git_path)
    if linked(git_path) or not git_path.is_dir():
        return 'Contains a linked Git worktree'
    git = shutil.which('git')
    if not git:
        return 'Contains a Git clone; Git is not available to check it'
    command = [git, '--git-dir', str(git_path), '-c', 'core.fsmonitor=false']
    environment = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0')
    environment.pop('GIT_DIR', None)
    environment.pop('GIT_WORK_TREE', None)

    def run(*arguments):
        return subprocess.run(command + list(arguments), capture_output=True, text=True, timeout=60,
                              env=environment, stdin=subprocess.DEVNULL, check=False)
    try:
        if run('rev-parse', '--verify', '--quiet', 'refs/stash').returncode == 0:
            return 'Contains a Git clone with stashed changes'
        local = run('rev-list', '--max-count=1', 'HEAD', '--branches', '--not', '--remotes', '--tags')
    except (OSError, subprocess.SubprocessError):
        return 'Contains a Git clone that could not be checked'
    if local.returncode:
        return 'Contains a Git clone that could not be checked'
    if local.stdout.strip() and not _held_by_local_origin(run, environment) and not _fetched(run, git_path):
        return 'Contains a Git clone with commits that are not on its remote'
    return ''


NETWORK_URL = re.compile(r'(?:https?|ssh|git)://\S+|[\w.-]+@[\w.-]+:\S+')


def _fetched(run, git_path):
    """True when every local commit came from a commit fetched by its id from a network remote.

    Builds pin a dependency with ``git init``, ``git fetch --depth 1 URL REV`` and a detached
    checkout: no remote is configured, so no remote-tracking branch names the commit, yet
    nothing in the clone exists only here. FETCH_HEAD records each fetched commit and its
    source. Only network sources count; a commit made on top of a fetched one keeps the clone.
    """
    record = git_path / 'FETCH_HEAD'
    try:
        if linked(record) or not record.is_file() or record.stat().st_size > 65536:
            return False
        lines = record.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return False
    fetched = []
    for line in lines:
        sha, _, rest = line.partition('\t')
        source = rest.rpartition(' of ')[2].strip()
        if re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', sha) and NETWORK_URL.fullmatch(source):
            fetched.append(sha)
    if not fetched:
        return False
    try:
        local = run('rev-list', '--max-count=1', 'HEAD', '--branches', '--not', '--remotes', '--tags', *fetched)
    except (OSError, subprocess.SubprocessError):
        return False
    return not local.returncode and not local.stdout.strip()


def _held_by_local_origin(run, environment):
    """True when a local repository this clone fetches from already reaches every local commit.

    Source snapshots clone the checkout and its submodules from their folders on this Mac,
    then check out the pinned commits. A pin is usually detached, so no remote-tracking
    branch names it, yet the folder the clone came from has it. Only a remote that is an
    existing local folder counts, and only if its own branches, tags or HEAD reach each
    local tip of the clone: unreachable objects there can be garbage-collected.
    """
    try:
        tips = run('rev-list', '--no-walk', 'HEAD', '--branches')
        urls = run('config', '--get-regexp', r'^remote\..*\.url$')
    except (OSError, subprocess.SubprocessError):
        return False
    tips = [line.strip() for line in tips.stdout.splitlines() if line.strip()] if not tips.returncode else []
    if not tips or urls.returncode:
        return False
    git = shutil.which('git')
    for line in urls.stdout.splitlines():
        url = line.partition(' ')[2].strip()
        if url.startswith('file://'):
            url = url[len('file://'):]
        origin = Path(url)
        if not origin.is_absolute() or not origin.is_dir():
            continue

        def ask(*arguments, origin=origin):
            return subprocess.run([git, '-C', str(origin), '-c', 'core.fsmonitor=false', *arguments],
                                  capture_output=True, text=True, timeout=60, env=environment,
                                  stdin=subprocess.DEVNULL, check=False)
        try:
            # Commits the origin cannot reach from any ref or its HEAD exist only in the clone.
            missing = ask('rev-list', '--max-count=1', *tips, '--not', '--all', 'HEAD')
        except (OSError, subprocess.SubprocessError):
            continue
        if not missing.returncode and not missing.stdout.strip():
            return True
    return False


def remove_tree(path, *, ownership_files=()):
    """Remove caller-owned scratch, bounding Windows executable-release waits."""
    deadline = time.monotonic() + 3
    while True:
        try:
            return (_remove_owned_tree_once(path, ownership_files) if ownership_files
                    else _remove_tree_once(path))
        except PermissionError as error:
            if (os.name != 'nt' or getattr(error, 'winerror', None) not in (5, 32, 33)
                    or time.monotonic() >= deadline):
                raise
            time.sleep(.05)


def _remove_owned_tree_once(path, ownership_files):
    """Keep ownership proof until bulk removal finishes, including hard stops."""
    path = native_path(path)
    names = set(ownership_files)
    if any(not isinstance(name, str) or name in {'', '.', '..'} or '/' in name or '\\' in name for name in names):
        raise ValueError('Ownership proof must name direct files only.')
    if any(linked(part) for part in (path, *path.parents)):
        raise ValueError('Owned removal refuses linked directories.')
    for name in names:
        marker = path / name
        if linked(marker) or not marker.is_file():
            raise ValueError('Ownership proof changed before removal.')
    original = path.stat()
    try:
        for child in path.iterdir():
            if child.name not in names:
                _remove_tree_once(child)
        for name in names:
            _remove_tree_once(path / name)
        path.rmdir()
    except BaseException:
        # Failed cleanup must not make an old tree look recently used.
        try:
            current = path.stat()
            if (current.st_dev, current.st_ino) == (original.st_dev, original.st_ino) and not linked(path):
                os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        except OSError:
            pass
        raise


def _remove_tree_once(path):
    path = native_path(path)
    def readonly(function, name, error):
        target = Path(name)
        if os.name != 'nt' and isinstance(error, PermissionError) and function in {os.unlink, os.rmdir}:
            # Go deliberately stores extracted modules in 0555 directories.
            # POSIX unlink depends on the parent directory, not file write bits.
            # Repair only our own non-writable parent inside this selected tree;
            # an ACL, foreign owner, linked path or writable-parent failure stays
            # a real error rather than triggering broad chmod/retry behavior.
            boundary = Path(os.path.abspath(path))
            parent = Path(os.path.abspath(target.parent))
            try:
                relative = parent.relative_to(boundary)
            except ValueError:
                raise error
            chain = [boundary, *(boundary.joinpath(*relative.parts[:i]) for i in range(1, len(relative.parts) + 1))]
            if linked(target) or any(linked(part) for part in chain):
                raise error
            mode = parent.stat()
            if mode.st_uid != os.geteuid() or mode.st_mode & stat.S_IWUSR:
                raise error
            parent.chmod(mode.st_mode | stat.S_IWUSR | stat.S_IXUSR)
            function(name)
            return
        if (os.name != 'nt' or not isinstance(error, PermissionError) or linked(target)
                or target.stat().st_mode & stat.S_IWRITE):
            raise error
        target.chmod(target.stat().st_mode | stat.S_IWRITE)
        function(name)
    if path.is_symlink():
        path.unlink()
    elif is_junction(path):
        path.rmdir()
    elif path.is_file():
        try:
            path.unlink()
        except PermissionError as error:
            readonly(os.unlink, str(path), error)
    else:
        shutil.rmtree(path, onexc=readonly)


def set_workflow_hold(path, owner, *, days=7):
    _update_workflow_hold(path, owner, release=False, days=days)


def release_workflow_hold(path, owner):
    _update_workflow_hold(path, owner, release=True)


def _update_workflow_hold(path, owner, *, release, days=7):
    """Retain paused outputs without changing source/snapshot contents."""
    from .profiles import load_profile, save_profile
    path = Path(path)
    record = path.parent / ('.' + path.name + '.manager-holds.json')
    with workspace_lock(record.with_suffix('.lock')):
        values = load_profile(record)
        leases = values.setdefault('leases', {})
        if release:
            leases.pop(owner, None)
        else:
            leases[owner] = time.time() + days * 86400
        save_profile(record, values, allowed={'leases'})


def durable_hold(path, owner, *, days=7, release=False):
    """Compatibility entry point for project retention policies."""
    if release:
        return release_workflow_hold(path, owner)
    return set_workflow_hold(path, owner, days=days)


def has_retention_protection(path):
    return bool(protection_reason(path))


def _hold_expirations(record):
    record = native_path(record)
    from .profiles import load_profile
    if linked(record):
        raise ValueError('Linked workflow hold record.')
    leases = load_profile(record).get('leases', {})
    if not isinstance(leases, dict) or any(
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0 for value in leases.values()):
        raise ValueError('Invalid workflow hold expiry.')
    return leases.values()


def _hold_protection_reason(path):
    record = path.parent / ('.' + path.name + '.manager-holds.json')
    try:
        expires = max(_hold_expirations(record), default=0)
        if expires > time.time():
            until = datetime.fromtimestamp(expires, timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
            return 'Retained for workflow review/reconciliation until ' + until
    except (OSError, ValueError, TypeError, OverflowError, AttributeError):
        return 'Unreadable workflow hold; protected' # Never sweep uncertain ownership.
    return ''


def protection_reason(path):
    """Explain persistent protection separately from an active operation lease."""
    path = Path(path)
    if reason := _hold_protection_reason(path):
        return reason
    try:
        return 'Pinned by .keep' if has_keep_marker(path) else ''
    except OSError:
        return 'Unreadable pin state; protected'


def has_keep_marker(path):
    """User pins also cover rebuildable caches; workflow holds cover evidence."""
    # A pin anywhere inside an owned tree also protects its enclosing snapshot.
    def unreadable(error):
        raise error
    for folder, directories, files in os.walk(native_path(path), followlinks=False, onerror=unreadable):
        directories[:] = [name for name in directories if not linked(Path(folder) / name)]
        if '.keep' in files:
            return True
    return False


def nested_workflow_hold_reason(path):
    """A disposable enclosing checkout must not swallow its retained children."""
    def unreadable(error):
        raise error
    try:
        for folder, directories, files in os.walk(native_path(path), followlinks=False, onerror=unreadable):
            directories[:] = [name for name in directories if not linked(Path(folder) / name)]
            for name in files:
                if not name.startswith('.') or not name.endswith('.manager-holds.json'):
                    continue
                record = Path(folder) / name
                if linked(record):
                    return 'Unreadable nested workflow hold; protected'
                if any(expires > time.time() for expires in _hold_expirations(record)):
                    return 'Contains retained workflow outputs; protected'
    except (OSError, ValueError, TypeError, AttributeError):
        return 'Unreadable nested workflow hold; protected'
    return ''


def tree_protection_reason(path):
    """Check pins and workflow holds in one pass over command scratch."""
    if reason := _hold_protection_reason(path):
        return reason
    pending = [native_path(path)]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        if os.name != 'nt' or not linked(Path(entry.path)):
                            pending.append(entry.path)
                        continue
                    if entry.name == '.keep':
                        return 'Pinned by .keep'
                    if entry.name.startswith('.') and entry.name.endswith('.manager-holds.json'):
                        record = Path(entry.path)
                        if linked(record):
                            return 'Unreadable nested workflow hold; protected'
                        if any(expires > time.time() for expires in _hold_expirations(record)):
                            return 'Contains retained workflow outputs; protected'
    except (OSError, ValueError, TypeError, AttributeError):
        return 'Unreadable nested workflow hold or pin state; protected'
    return ''


def allocated_bytes(path):
    """Measure owned tree allocation without following directory or file links."""
    total = 0
    pending = [Path(path)]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or (os.name == 'nt' and linked(Path(entry.path))):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    pending.append(entry.path)
                else:
                    total += getattr(info, 'st_blocks', (info.st_size + 511) // 512) * 512
    return total


def beyond_keep(entries, *, keep=3, last_used, order_key=None):
    """Order entries beyond the newest count, using the same tie-break across policies."""
    return sorted(entries, key=order_key or (lambda p: (last_used(p), p.name)), reverse=True)[keep:]


def prune(root, *, eligible, keep=3, age_days=1, apply=False, lock_path=None, now=None, order_key=None,
          max_bytes=None, grace_days=0, last_used=None, protection=None, ownership_files=()):
    """Keep newest/pinned/locked trees; an optional budget can evict recent ones.

    A budget is soft: newest entries, active leases, pins and the grace period
    always win. Preview and apply use the same oldest-first pressure selection.
    """
    root = Path(root)
    if keep < 0 or age_days < 0 or grace_days < 0 or (max_bytes is not None and max_bytes < 0):
        raise ValueError('Retention requires nonnegative count, age and budget.')
    if not root.exists():
        return []
    if any(linked(part) for part in (root, *root.parents)):
        return []
    now = time.time() if now is None else now
    last_used = last_used or (lambda p: p.stat().st_mtime)
    rows = []
    lock_path = lock_path or (lambda path: root / ('.' + path.name + '.retention.lock'))
    with workspace_lock(root / '.retention.lock'):
        entries = [p for p in root.iterdir() if not linked(p) and p.is_dir() and eligible(p)]
        candidates = beyond_keep(entries, keep=keep, last_used=last_used, order_key=order_key)
        sizes = {path: allocated_bytes(path) for path in entries} if max_bytes is not None else {}
        remaining = sum(sizes.values())
        # Oldest first makes the pressure policy retain the most useful caches.
        if max_bytes is not None:
            candidates.reverse()
        for path in candidates:
            try:
                with workspace_lock(lock_path(path)):
                    age = now - last_used(path)
                    pressure = max_bytes is not None and remaining > max_bytes
                    if (age < grace_days * 86400 or (age < age_days * 86400 and not pressure)
                            or has_retention_protection(path) or protection and protection(path)):
                        continue
                    # Recheck caller ownership after acquiring the entry lock.
                    if (any(linked(part) for part in (path, *path.parents))
                            or not path.is_dir() or not eligible(path)):
                        continue
                    rows.append(str(path))
                    remaining -= sizes.get(path, 0)
                    if apply:
                        remove_tree(path, ownership_files=ownership_files)
            except RuntimeError:
                # A running build or snapshot materializer owns this entry.
                continue
    return rows


@contextmanager
def lease(path):
    """Mark a build active and refresh its retention age even after failure."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with workspace_lock(path.parent / ('.' + path.name + '.retention.lock')):
        path.mkdir(exist_ok=True)
        os.utime(path, None)
        try:
            yield
        finally:
            if path.exists():
                os.utime(path, None)


def prune_cache_groups(groups, *, age_days, max_bytes, grace_days=0, apply=False, now=None):
    """Share a cache budget across declared roots without relaxing their locks.

    Each group uses prune's ownership/pin checks. Revalidate the exact selected
    child under those same locks on application; an intervening writer wins.
    """
    now = time.time() if now is None else now
    if min(age_days, max_bytes, grace_days) < 0:
        raise ValueError('Cache retention requires nonnegative age and budget.')
    candidates = []
    for spec in groups:
        options = {key: value for key, value in spec.items() if key not in {'last_used', 'ownership_files'}}
        for row in owned_entries(**options):
            path = Path(row['path'])
            try:
                stamp = spec.get('last_used', lambda p: p.stat().st_mtime)(path)
                if row['allocated_bytes'] is not None:
                    candidates.append((stamp, str(path), row['allocated_bytes'], spec, bool(row['protected'])))
            except OSError:
                continue
    remaining = sum(size for _, _, size, _, _ in candidates)
    selected_paths = []
    for stamp, name, size, spec, protected in sorted(candidates, key=lambda row: (row[0], row[1])):
        age = now - stamp
        if protected or age < grace_days * 86400 or age < age_days * 86400 and remaining <= max_bytes:
            continue
        options = dict(spec)
        eligible = options.pop('eligible')
        rows = prune(**options, eligible=lambda p, name=name, eligible=eligible: str(p) == name and eligible(p),
                     keep=0, age_days=0, grace_days=grace_days, now=now, apply=apply)
        if rows:
            remaining -= size
            selected_paths.extend(rows)
    return selected_paths


def owned_entries(root, *, eligible, lock_path=None, protection=None, ownership_files=()):
    """List explicitly owned outputs; manual cleanup ignores automatic age limits."""
    root = Path(root)
    if not root.is_dir() or any(linked(p) for p in (root, *root.parents)):
        return []
    lock_path = lock_path or (lambda path: root / ('.' + path.name + '.retention.lock'))
    rows = []
    with workspace_lock(root / '.retention.lock'):
        for path in sorted(root.iterdir()):
            if linked(path) or not path.is_dir() or not eligible(path):
                continue
            reason = ''
            try:
                with workspace_lock(lock_path(path)):
                    if (any(linked(part) for part in (path, *path.parents))
                            or not path.is_dir() or not eligible(path)):
                        continue
                    reason = protection_reason(path) or (protection(path) if protection else '')
            except RuntimeError:
                reason = 'In use by an active operation'
            try:
                size = allocated_bytes(path)
            except OSError:
                size = None
            rows.append(dict(name=path.name, path=str(path), protected=reason, allocated_bytes=size))
    return rows


def delete_owned(root, names, *, eligible, lock_path=None, protection=None, ownership_files=()):
    """Revalidate explicit direct children while holding the retention and lease locks."""
    root = Path(root)
    if not root.is_dir() or any(linked(p) for p in (root, *root.parents)):
        raise ValueError('Cleanup root is missing or linked; nothing was deleted.')
    lock_path = lock_path or (lambda path: root / ('.' + path.name + '.retention.lock'))
    removed, skipped = [], []
    with workspace_lock(root / '.retention.lock'):
        for name in dict.fromkeys(names):
            if name in ('', '.', '..') or Path(name).name != name or '/' in name or '\\' in name:
                raise ValueError('Cleanup accepts owned direct child names only.')
            path = root / name
            if linked(path) or not path.is_dir() or not eligible(path):
                skipped.append(name + ': no longer an owned output')
                continue
            try:
                with workspace_lock(lock_path(path)):
                    if (any(linked(part) for part in (path, *path.parents))
                            or not path.is_dir() or not eligible(path)):
                        skipped.append(name + ': no longer an owned output')
                        continue
                    reason = protection_reason(path) or (protection(path) if protection else '')
                    if reason:
                        skipped.append(name + ': ' + reason)
                        continue
                    remove_tree(path, ownership_files=ownership_files)
                    removed.append(str(path))
            except (RuntimeError, OSError, ValueError) as error:
                skipped.append(name + ': ' + str(error))
    return dict(removed=removed, skipped=skipped)


# Compatibility names for project storage policies.
pinned = has_retention_protection
explicitly_pinned = has_keep_marker
