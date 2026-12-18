# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The disk-space window names unowned simulators in its summary and lists them by size."""
from pathlib import Path
import time
import unittest

from PySide6.QtCore import QThreadPool, Qt
from PySide6.QtWidgets import QApplication

from fixture_directory import TemporaryDirectory
from build_manager.project_space import SpaceNode, UNOWNED
from build_manager.space_ui import ProjectSpaceDialog


def simulators(cancelled):
    hand_made = SpaceNode('Portal 2 Client Check', '/Devices/X', 3_000_000_000, 'iOS-27-3 · UDID X')
    group = SpaceNode(UNOWNED, '', hand_made.size, 'Not an Xcode default', [hand_made])
    return SpaceNode('iOS simulators', '/Devices', group.size, '1 simulators', [group],
                     warning='1 unowned simulator (3.0 GB)')


class SpaceDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_summary_names_unowned_simulators(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'project'
            (root / 'src').mkdir(parents=True)
            (root / 'src' / 'main.py').write_bytes(b'x' * 100)
            dialog = ProjectSpaceDialog('Fixture', root, outside=[('iOS simulators (shared)', simulators, 'Shared')])
            self.addCleanup(dialog.deleteLater)
            QThreadPool.globalInstance().waitForDone(10_000)
            deadline = time.monotonic() + 10
            while not dialog.trees and time.monotonic() < deadline:
                dialog.collect()
                self.app.processEvents()
            self.assertIn('1 unowned simulator (3.0 GB)', dialog.summary.text())
            dialog.scope.setCurrentIndex(dialog.scope.findData('outside'))
            simulators_key = dialog.list.topLevelItem(0).data(0, Qt.ItemDataRole.UserRole)
            dialog.open_key(simulators_key)
            self.assertEqual(dialog.list.topLevelItem(0).text(0), UNOWNED)
            dialog.open_key(dialog.list.topLevelItem(0).data(0, Qt.ItemDataRole.UserRole))
            self.assertEqual(dialog.list.topLevelItem(0).text(0), 'Portal 2 Client Check')
            dialog.done(0)


if __name__ == '__main__':
    unittest.main()
