# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from build_manager import coredevice_deltas
from build_manager.coredevice_deltas import BLOCKED, remove, superseded, sweep

PHONE = '7AF43CD1-3BEA-461C-8558-07BB150E2565'
TABLET = '86DE4D18-0992-43E1-BCC8-30959682B5E4'


class CoreDeviceCopies(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / 'AppInstallationBinaryDeltas'
        self.now = time.time()

    def copy(self, bundle, build, device, age):
        folder = self.root / bundle / (build * 64) / device
        app = folder / bundle / 'Stashed/App.app'
        app.mkdir(parents=True)
        (app / 'App').write_bytes(b'x' * 4096)
        stamp = self.now - age
        os.utime(folder, (stamp, stamp))
        return folder

    def test_keeps_the_newest_copy_per_app_and_device(self):
        oldest = self.copy('org.example.game', 'a', PHONE, 7200)
        newest = self.copy('org.example.game', 'b', PHONE, 3600)
        tablet = self.copy('org.example.game', 'a', TABLET, 9000)
        other = self.copy('org.example.other', 'c', PHONE, 9000)
        rows, blocked = superseded(root=self.root, now=self.now, is_installing=lambda: False)
        self.assertEqual(blocked, '')
        self.assertEqual([row['path'] for row in rows], [str(oldest)])
        outcome = sweep(root=self.root, now=self.now, is_installing=lambda: False)
        self.assertEqual(outcome['removed'], [str(oldest)])
        self.assertGreater(outcome['regained'], 0)
        self.assertTrue(all(path.is_dir() for path in (newest, tablet, other)))
        # A build folder still holding another device's copy stays.
        self.assertTrue(tablet.parent.is_dir())

    def test_recent_copies_running_installs_and_other_apps_are_left_alone(self):
        self.copy('org.example.game', 'a', PHONE, 60)
        self.copy('org.example.game', 'b', PHONE, 30)
        self.assertEqual(superseded(root=self.root, now=self.now, is_installing=lambda: False)[0], [])
        old = self.copy('org.example.other', 'c', PHONE, 7200)
        self.copy('org.example.other', 'd', PHONE, 3600)
        self.assertEqual(superseded(root=self.root, now=self.now, is_installing=lambda: True),
                         ([], 'A device install is running.'))
        rows, _ = superseded(root=self.root, bundles={'org.example.game'}, now=self.now,
                             is_installing=lambda: False)
        self.assertEqual(rows, [])
        rows, _ = superseded(root=self.root, now=self.now, is_installing=lambda: False)
        self.assertEqual([row['path'] for row in rows], [str(old)])
        self.assertIn('install is running', remove(rows, root=self.root, now=self.now,
                                                   is_installing=lambda: True)['skipped'][0])
        # The reviewed copy became the newest for its device before removal: it stays.
        stamp = self.now - 10
        os.utime(old, (stamp, stamp))
        outcome = remove(rows, root=self.root, now=self.now, is_installing=lambda: False)
        self.assertEqual(outcome['removed'], [])
        self.assertIn('newest', outcome['skipped'][0])
        self.assertTrue(old.is_dir())

    def test_linked_and_foreign_names_are_never_removed(self):
        self.copy('org.example.game', 'a', PHONE, 7200)
        self.copy('org.example.game', 'b', PHONE, 3600)
        outside = self.root.parent / 'outside'
        outside.mkdir()
        (self.root / 'org.example.game' / ('c' * 64)).mkdir()
        try:
            (self.root / 'org.example.game' / ('c' * 64) / TABLET).symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('Host cannot create symlinks.')
        (self.root / 'org.example.game' / 'not-a-build').mkdir()
        rows, _ = superseded(root=self.root, now=self.now, is_installing=lambda: False)
        self.assertEqual(len(rows), 1)
        self.assertTrue(outside.is_dir())

    def test_privacy_block_is_reported_not_raised(self):
        self.copy('org.example.game', 'a', PHONE, 7200)
        with patch.object(coredevice_deltas, '_copies', side_effect=PermissionError('Operation not permitted')):
            self.assertEqual(superseded(root=self.root, now=self.now, is_installing=lambda: False), ([], BLOCKED))
            self.assertEqual(sweep(root=self.root, now=self.now, is_installing=lambda: False)['skipped'], [BLOCKED])


    def test_access_problem_names_only_a_privacy_block(self):
        from build_manager.coredevice_deltas import access_problem
        self.assertEqual(access_problem(self.root), '')  # no device installs yet
        self.copy('org.example.game', 'a', PHONE, 60)
        self.assertEqual(access_problem(self.root), '')
        with patch.object(Path, 'iterdir', side_effect=PermissionError('Operation not permitted')):
            self.assertEqual(access_problem(self.root), BLOCKED)


@unittest.skipUnless(os.environ.get('QT_QPA_PLATFORM') == 'offscreen', 'GUI checks run offscreen')
class LaunchWarning(unittest.TestCase):
    def test_launch_warns_only_when_macos_blocks_access(self):
        from PySide6.QtWidgets import QApplication, QWidget
        from build_manager.app import warn_without_disk_access
        QApplication.instance() or QApplication([])
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        with patch.object(coredevice_deltas, 'access_problem', return_value=''):
            self.assertIsNone(warn_without_disk_access(parent))
        with patch.object(coredevice_deltas, 'access_problem', return_value=BLOCKED):
            box = warn_without_disk_access(parent)
        self.addCleanup(box.close)
        self.assertIn('Full Disk Access', box.informativeText())


if __name__ == '__main__':
    unittest.main()
