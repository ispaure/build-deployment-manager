# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""File digests reused while a file's stat signature is unchanged, within an explicit scope.

Verification code calls :func:`file_digest`. Outside a scope it always hashes
the file. Inside :func:`digest_scope` a file is hashed once and its digest is
reused until its device, inode, size, modification or change time differs:
any write, replacement or ``touch`` changes the signature. A digest is only
remembered when the signature was identical before and after hashing, so a
file that changed while it was read is hashed again next time.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import os

from commonUtils.runtime.streams import file_sha256

_LISTING_LIMIT = 4096
_listing_memo = {}
_scope = ContextVar('build_manager_digest_scope', default=None)


def signature(path):
    """The stat fields that change whenever a file's bytes can have changed."""
    info = os.stat(path)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def digest_scope(*, listing=False):
    """Reuse digests for the duration of one operation.

    ``listing=True`` shares a bounded process-wide memo between read-only
    storage listings, which re-verify the same retained files on every refresh.
    Destructive or approving operations use a fresh memo of their own.
    """
    token = _scope.set(_listing_memo if listing else {})
    try:
        yield
    finally:
        _scope.reset(token)


def file_digest(path, *, cancelled=lambda: False):
    """SHA-256 of ``path``, reused within the active :func:`digest_scope`."""
    memo = _scope.get()
    if memo is None:
        return file_sha256(path, cancelled=cancelled)
    key = os.fspath(path)
    before = signature(key)
    cached = memo.get(key)
    if cached is not None and cached[0] == before:
        return cached[1]
    digest = file_sha256(path, cancelled=cancelled)
    if signature(key) == before:
        if memo is _listing_memo and len(memo) >= _LISTING_LIMIT:
            memo.clear()
        memo[key] = (before, digest)
    return digest
