# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Live test-tree updates keep item identities and only skip rows that did not change."""
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem

from build_manager.test_tree_ui import update_test_children


class TestTreeUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.row = QTreeWidgetItem(['step'])
        self.tree.addTopLevelItem(self.row)
        self.phase = SimpleNamespace(test_files=('tests/a/test_one.py', 'tests/b/test_two.py'), artifact_types={})

    def fact(self, tests, seconds=1):
        return dict(status='running', seconds=seconds, live_tests=tests)

    def items(self, parent=None):
        parent = parent or self.row
        found = {}
        for index in range(parent.childCount()):
            child = parent.child(index)
            found[child.text(0)] = child
            found.update(self.items(child))
        return found

    def test_unchanged_rows_keep_identity_and_changed_rows_update(self):
        tests = [dict(name='test_alpha', file='tests/a/test_one.py', status='passed', seconds=1.0),
                 dict(name='test_beta', file='tests/b/test_two.py', status='passed', seconds=2.0)]
        update_test_children(self.row, 'step', self.fact(tests), self.phase)
        before = self.items()
        self.assertEqual(set(before), {'tests', 'a', 'b', 'test_one.py', 'test_two.py', 'test_alpha', 'test_beta'})

        changed = [dict(tests[0]), dict(tests[1], status='failed', message='boom')]
        update_test_children(self.row, 'step', self.fact(changed, seconds=2), self.phase)
        after = self.items()
        self.assertTrue(all(after[name] is before[name] for name in before))
        self.assertEqual(after['test_beta'].text(1), 'Failed')
        self.assertIn('boom', after['test_beta'].toolTip(0))
        self.assertEqual(after['test_beta'].data(0, Qt.ItemDataRole.UserRole + 1)['message'], 'boom')
        self.assertEqual(after['test_alpha'].text(1), 'Passed')

    def test_removed_and_reordered_tests_are_reflected(self):
        tests = [dict(name=name, status='passed', seconds=1.0) for name in ('one', 'two', 'three')]
        update_test_children(self.row, 'step', self.fact(tests), None)
        update_test_children(self.row, 'step', self.fact([tests[2], tests[0]], seconds=2), None)
        self.assertEqual([self.row.child(i).text(0) for i in range(self.row.childCount())], ['three', 'one'])


if __name__ == '__main__':
    unittest.main()
