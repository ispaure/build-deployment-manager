# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Views hidden behind another stage or tab defer periodic work until they are shown."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QLabel, QStackedWidget

from build_manager.workflow_ui import WorkflowGraphView, offscreen_in_shown_window


class HiddenRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_never_shown_windows_keep_refreshing(self):
        view = WorkflowGraphView()
        self.addCleanup(view.close)
        self.assertFalse(offscreen_in_shown_window(view))
        with patch.object(view.scroll, 'fit_map') as fit:
            view.center_map()
        fit.assert_called_once()

    def test_hidden_map_refits_once_when_shown(self):
        stack = QStackedWidget()
        self.addCleanup(stack.close)
        front, view = QLabel('Choose work'), WorkflowGraphView()
        stack.addWidget(front)
        stack.addWidget(view)
        stack.show()
        self.app.processEvents()
        self.assertTrue(offscreen_in_shown_window(view))
        with patch.object(view.scroll, 'fit_map') as fit:
            view.center_map()
            view.center_map()
            fit.assert_not_called()
            stack.setCurrentWidget(view)
            self.app.processEvents()
            self.assertFalse(offscreen_in_shown_window(view))
            self.assertEqual(fit.call_count, 1)


if __name__ == '__main__':
    unittest.main()
