# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Checkout identity for reproducibility, without importing any project."""
import hashlib
from pathlib import Path
import subprocess

API_VERSION = 1


MAX_CHANGES = 500
# Paths a run never imports or executes: documentation, the Manager's own tests and scratch.
UNUSED_PREFIXES = ('docs/', 'tests/', 'Python/tests/', 'tmp/', '.github/', '.claude/')
UNUSED_SUFFIXES = ('.md', '.rst')


def _file_digest(path):
    if path.is_symlink():
        return 'link:' + str(path.readlink())
    if not path.is_file():
        return 'absent' if not path.exists() else 'directory'
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def used_by_runs(path):
    """Whether an uncommitted path could change what a run executes; anything unrecognised could."""
    return not (path.startswith(UNUSED_PREFIXES) or path.endswith(UNUSED_SUFFIXES))


def checkout_identity(root):
    root = Path(root)
    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], timeout=30)
    try:
        commit = git('rev-parse', 'HEAD').decode().strip()
        digest = hashlib.sha256(commit.encode())
        status = git('status', '--porcelain', '-z')
        digest.update(git('diff', '--binary', 'HEAD'))
        for raw in sorted(set(git('ls-files', '-o', '--exclude-standard', '-z').split(b'\0'))):
            if not raw:
                continue
            path = root / raw.decode('utf-8', errors='surrogateescape')
            digest.update(raw)
            if path.is_file() and not path.is_symlink():
                with path.open('rb') as stream:  # Chunked: untracked files can be large.
                    for chunk in iter(lambda: stream.read(1 << 20), b''):
                        digest.update(chunk)
        names = {raw for raw in git('diff', '--name-only', '-z', 'HEAD').split(b'\0') if raw}
        names.update(raw for raw in git('ls-files', '-o', '--exclude-standard', '-z').split(b'\0') if raw)
        identity = dict(commit=commit, dirty=bool(status), fingerprint=digest.hexdigest())
        if names and len(names) <= MAX_CHANGES:
            # Per-file digests let a resume tell edits to docs or tests from edits to code it runs.
            identity['changes'] = {raw.decode('utf-8', errors='surrogateescape'): _file_digest(root / raw.decode(
                'utf-8', errors='surrogateescape')) for raw in sorted(names)}
        return identity
    except (OSError, subprocess.SubprocessError):
        return dict(commit=None, dirty=None, fingerprint=None, installed=True)


def source_revision(root, names=()):
    """The Git commit a capture came from, whether its paths differ from it, and a describe.

    Captured sources carry no .git, and Git run inside one finds the live checkout around
    it, so operations read these values instead (see revision_environment). Returns {}
    outside a Git checkout.
    """
    def git(*args):
        return subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True,
                              timeout=30, check=True).stdout.strip()
    try:
        if git('rev-parse', '--show-toplevel') != str(Path(root).resolve()):
            return {}
        commit = git('rev-parse', 'HEAD')
        dirty = bool(git('status', '--porcelain', '-z', '--', *(names or ['.'])))
        describe = git('describe', '--tags', '--always', '--abbrev=12', commit)
    except (OSError, subprocess.SubprocessError):
        return {}
    return dict(commit=commit, dirty=dirty, describe=describe + ('-dirty' if dirty else ''))


REVISION_ENVIRONMENT = dict(commit='BUILD_MANAGER_SOURCE_COMMIT', dirty='BUILD_MANAGER_SOURCE_DIRTY',
                            describe='BUILD_MANAGER_SOURCE_DESCRIBE', release_tag='BUILD_MANAGER_RELEASE_TAG')


def revision_environment(source):
    """Operation variables naming the plan's captured revision; absent values are omitted."""
    result = {}
    for key, name in REVISION_ENVIRONMENT.items():
        value = source.get(key)
        if isinstance(value, bool):
            result[name] = '1' if value else '0'
        elif isinstance(value, str) and value:
            result[name] = value
    return result


def capture_engine_source_identity():
    import commonUtils
    root = Path(__file__).resolve().parents[2]
    return dict(api=API_VERSION, manager=checkout_identity(root),
                commonUtils=checkout_identity(Path(commonUtils.__file__).resolve().parent))


def engine_change(previous, current):
    """How the engine differs since a run started: None (same), unused edits only, or a change to review.

    The commit, the API version and every uncommitted edit to code a run executes need a review.
    Edits only to documentation, tests or scratch (``used_by_runs`` false) are recorded but let a
    run continue: an identity without per-file ``changes`` (older runs, or too many edits)
    compares strictly.
    """
    if previous is None or previous == current:
        return None
    unused = []
    if previous.get('api') != current.get('api'):
        return dict(review=True)
    for name in ('manager', 'commonUtils'):
        before, after = previous.get(name) or {}, current.get(name) or {}
        if before == after:
            continue
        if before.get('commit') != after.get('commit') or 'changes' not in before and before.get('dirty') \
                or 'changes' not in after and after.get('dirty'):
            return dict(review=True)
        old, new = before.get('changes', {}), after.get('changes', {})
        changed = sorted(path for path in set(old) | set(new) if old.get(path) != new.get(path))
        if not changed or any(used_by_runs(path) for path in changed):
            return dict(review=True)
        unused.extend(f'{name}: {path}' for path in changed)
    if set(previous) - {'api', 'manager', 'commonUtils'} or set(current) - {'api', 'manager', 'commonUtils'}:
        return dict(review=True)
    return dict(review=False, unused=unused)


def engine_review(previous, current):
    """The engine change a resume must review, or None when it can continue as is."""
    change = engine_change(previous, current)
    if change is None or not change['review']:
        return None
    return dict(previous=previous, current=current, identity=engine_review_identity(previous, current))


def engine_review_identity(previous, current):
    """Bind explicit continuation review to both exact engine identities."""
    import json
    return hashlib.sha256(json.dumps(dict(previous=previous, current=current),
        sort_keys=True, separators=(',', ':')).encode()).hexdigest()
