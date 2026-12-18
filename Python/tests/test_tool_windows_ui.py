# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Storage and disk-space windows stay open beside the Manager without blocking it."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from build_manager.app import ManagerWindow
from build_manager.registry import Registry


class Busy(QDialog):
    """A window that refuses to close until its current removal finishes."""
    close_requested = False
    finishing = False

    def reject(self):
        if self.finishing:
            self.close_requested = True
            return
        super().reject()


class ToolWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.window = ManagerWindow(Registry(Path(directory.name)))
        self.addCleanup(self.window.deleteLater)
        self.window.show()

    def test_storage_window_is_not_modal_and_is_reused_per_project(self):
        created = []

        def create():
            created.append(QDialog(self.window))
            return created[-1]

        first = self.window.show_tool_window(('storage', 'one'), create)
        self.assertFalse(first.isModal())
        self.assertEqual(first.windowModality(), Qt.WindowModality.NonModal)
        self.assertTrue(first.isVisible())
        self.assertIsNone(QApplication.activeModalWidget())
        self.assertIs(self.window.show_tool_window(('storage', 'one'), create), first)
        other = self.window.show_tool_window(('storage', 'two'), create)
        self.assertIsNot(other, first)
        self.assertEqual(len(created), 2)
        first.close()
        self.assertNotIn(('storage', 'one'), self.window.tool_windows)
        self.assertIn(('storage', 'two'), self.window.tool_windows)
        self.assertTrue(self.window.close_tool_windows())
        self.window.close()

    def test_quit_waits_for_a_storage_window_finishing_a_removal(self):
        busy = self.window.show_tool_window(('storage', 'one'), lambda: Busy(self.window))
        busy.finishing = True
        self.window.close()
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.quit_after_tool_windows)
        refreshed = []
        self.assertIsNone(self.window.show_tool_window(('space', 'one'), lambda: refreshed.append(1)))
        self.assertEqual(refreshed, [])
        busy.finishing = False
        busy.reject()
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())


if __name__ == '__main__':
    unittest.main()
