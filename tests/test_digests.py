# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Scoped digests are reused only while a file's stat signature is unchanged."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from commonUtils.runtime.streams import file_sha256
from build_manager import digests
from build_manager.digests import digest_scope, file_digest


class DigestScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'artifact.bin'
        self.path.write_bytes(b'first')
        self.calls = []
        def counting(path, **options):
            self.calls.append(Path(path))
            return file_sha256(path, **options)
        patcher = patch.object(digests, 'file_sha256', side_effect=counting)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_outside_a_scope_every_call_hashes(self):
        file_digest(self.path)
        file_digest(self.path)
        self.assertEqual(len(self.calls), 2)

    def test_scope_reuses_unchanged_files_and_forgets_on_exit(self):
        with digest_scope():
            first = file_digest(self.path)
            self.assertEqual(file_digest(self.path), first)
        self.assertEqual(len(self.calls), 1)
        with digest_scope():
            file_digest(self.path)
        self.assertEqual(len(self.calls), 2)

    def test_any_rewrite_or_replacement_is_hashed_again(self):
        with digest_scope():
            first = file_digest(self.path)
            self.path.write_bytes(b'other')  # Same size, new content.
            second = file_digest(self.path)
            self.assertNotEqual(first, second)
            replacement = self.path.with_name('replacement.bin')
            replacement.write_bytes(b'first')
            os.replace(replacement, self.path)
            self.assertEqual(file_digest(self.path), first)
        self.assertEqual(len(self.calls), 3)

    def test_a_file_changed_while_hashing_is_not_remembered(self):
        original = digests.signature
        seen = []
        def shifting(path):
            seen.append(path)
            value = original(path)
            return value if len(seen) % 2 else (*value[:-1], value[-1] + 1)
        with digest_scope(), patch.object(digests, 'signature', side_effect=shifting):
            file_digest(self.path)
            file_digest(self.path)
        self.assertEqual(len(self.calls), 2)

    def test_listing_scope_is_shared_between_listings(self):
        digests._listing_memo.clear()
        self.addCleanup(digests._listing_memo.clear)
        with digest_scope(listing=True):
            file_digest(self.path)
        with digest_scope(listing=True):
            file_digest(self.path)
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main()
