# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Orphaned Xcode DerivedData from a checkout's removed tmp/ build trees is found and removed, nothing else."""
import os
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import time
import unittest

from build_manager import xcode_derived_data as derived


class OrphanedDerivedDataTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix='derived-data-contract-')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.cache = self.root / 'DerivedData'
        self.cache.mkdir()
        self.checkout = self.root / 'checkout'
        (self.checkout / 'tmp').mkdir(parents=True)
        self.later = time.time() + 2 * derived.IDLE_SECONDS

    def folder(self, name, workspace, **extra):
        folder = self.cache / name
        folder.mkdir()
        (folder / 'info.plist').write_bytes(plistlib.dumps(dict(WorkspacePath=str(workspace), **extra)))
        (folder / 'Build').mkdir()
        (folder / 'Build/blob').write_bytes(b'x' * 4096)
        return folder

    def found(self, **options):
        return [Path(row['path']).name for row in derived.orphaned(self.checkout, cache_root=self.cache,
                                                                    now=self.later, **options)]

    def test_only_missing_workspaces_inside_this_checkouts_tmp_are_orphaned(self):
        tmp = self.checkout / 'tmp'
        self.folder('Gone-a', tmp / 'build-manager/runs/prepared-1/CMakeScratch/TryCompile-x/CMAKE_TRY_COMPILE.xcodeproj')
        present = tmp / 'build/App.xcodeproj'
        present.mkdir(parents=True)
        self.folder('Present-b', present)
        self.folder('Source-c', self.checkout / 'src/Gone.xcodeproj')  # outside tmp/: the person's own project
        self.folder('Other-d', self.root / 'other/tmp/Gone.xcodeproj')  # another checkout
        self.folder('Relative-e', 'tmp/Gone.xcodeproj')
        (self.cache / 'NoInfo-f').mkdir()
        (self.cache / 'ModuleCache.noindex').mkdir()
        self.assertEqual(self.found(), ['Gone-a'])

    def test_recently_used_folder_stays_until_idle(self):
        self.folder('Gone-a', self.checkout / 'tmp/x/App.xcodeproj')
        self.assertEqual(derived.orphaned(self.checkout, cache_root=self.cache), [])
        self.assertEqual(self.found(), ['Gone-a'])

    @unittest.skipUnless(Path('/private/tmp').is_dir() and Path('/tmp').is_symlink(), 'macOS /tmp alias')
    def test_temporary_alias_spellings_match(self):
        scratch = TemporaryDirectory(prefix='derived-data-alias-', dir='/private/tmp')
        self.addCleanup(scratch.cleanup)
        name = Path(scratch.name).name
        # Xcode records /private/tmp while the registration says /tmp, or the reverse.
        self.folder('Gone-a', Path('/private/tmp', name, 'tmp/x/App.xcodeproj'))
        self.folder('Gone-b', Path('/tmp', name, 'tmp/y/App.xcodeproj'))
        for checkout in (Path('/tmp', name), Path('/private/tmp', name)):
            rows = derived.orphaned(checkout, cache_root=self.cache, now=self.later)
            self.assertEqual([Path(row['path']).name for row in rows], ['Gone-a', 'Gone-b'])

    def test_linked_folder_and_cache_root_are_ignored(self):
        real = self.folder('Gone-a', self.checkout / 'tmp/x/App.xcodeproj')
        os.rename(real, self.root / 'elsewhere')
        os.symlink(self.root / 'elsewhere', self.cache / 'Gone-a')
        self.assertEqual(self.found(), [])
        linked = self.root / 'LinkedCache'
        os.symlink(self.cache, linked)
        self.assertEqual(derived.orphaned(self.checkout, cache_root=linked, now=self.later), [])

    def test_remove_rechecks_that_the_workspace_is_still_gone(self):
        workspace = self.checkout / 'tmp/x/App.xcodeproj'
        kept = self.folder('Back-a', workspace)
        gone = self.folder('Gone-b', self.checkout / 'tmp/y/App.xcodeproj')
        rows = derived.orphaned(self.checkout, cache_root=self.cache, now=self.later)
        workspace.mkdir(parents=True)
        outcome = derived.remove(rows)
        self.assertEqual(outcome['removed'], [str(gone)])
        self.assertEqual(len(outcome['skipped']), 1)
        self.assertTrue(kept.is_dir())
        self.assertFalse(gone.exists())

    def test_missing_cache_root_finds_nothing(self):
        self.assertEqual(derived.orphaned(self.checkout, cache_root=self.root / 'absent'), [])
        self.assertEqual(derived.sweep(self.checkout, cache_root=self.root / 'absent'),
                         dict(removed=[], skipped=[]))


if __name__ == '__main__':
    unittest.main()
