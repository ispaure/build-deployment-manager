# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The Manager settings page for the general Apple signing team."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication, QMessageBox

from build_manager import apple_signing
from build_manager.manager_settings_ui import AppleSigningPage
from build_manager.settings import SettingsStore

DESCRIPTOR = dict(apple_signing=dict(bundle_id='com.example.game'))


class AppleSigningPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.general = self.root / 'apple-signing.json'
        projects = {'own': dict(name='Own', root=str(self.root / 'own')),
                    'inherits': dict(name='Inherits', root=str(self.root / 'inherits')),
                    'unsigned': dict(name='Unsigned', root=str(self.root / 'unsigned'))}
        self.registry = SimpleNamespace(read=lambda: dict(projects=projects),
                                        path=self.root / 'projects' / 'index.json')
        descriptors = {str(self.root / 'own'): DESCRIPTOR, str(self.root / 'inherits'): DESCRIPTOR,
                       str(self.root / 'unsigned'): {}}
        patcher = mock.patch('build_manager.registry.read_project_descriptor',
                             side_effect=lambda root: (descriptors[str(root)], 'digest'))
        patcher.start()
        self.addCleanup(patcher.stop)
        environment = mock.patch.dict('os.environ', {apple_signing.GENERAL_ENVIRONMENT: str(self.general)})
        environment.start()
        self.addCleanup(environment.stop)
        apple_signing.save(DESCRIPTOR, self.root / 'projects/Own/profile.json', {'apple.team': 'OWNTEAM001'})

    def page(self):
        page = AppleSigningPage(SettingsStore(self.root), registry=self.registry, general_path=self.general)
        self.addCleanup(page.close)
        return page

    def cells(self, page):
        return [[page.table.item(row, column).text() for column in range(page.table.columnCount())]
                for row in range(page.table.rowCount())]

    def test_saving_the_general_team_shows_who_inherits_and_who_overrides_it(self):
        page = self.page()
        self.assertEqual(self.cells(page), [
            ['Inherits', '—', 'Not set', 'Automatic', 'Not set'],
            ['Own', 'OWNTEAM001', 'Project setting', 'Automatic', 'Not set']])
        page.team.setText('team000001')
        page.save_button.click()
        self.assertEqual(apple_signing.general(self.general), {'apple.team': 'TEAM000001', 'apple.profile': 'automatic'})
        self.assertEqual(self.cells(page), [
            ['Inherits', 'TEAM000001', 'Manager general setting', 'Automatic', 'Manager general setting'],
            ['Own', 'OWNTEAM001', 'Project setting', 'Automatic', 'Manager general setting']])
        self.assertEqual(self.page().team.text(), 'TEAM000001')

    def test_an_invalid_team_is_refused_without_saving(self):
        page = self.page()
        page.team.setText('short')
        with mock.patch('build_manager.ui_components.show_error') as shown:
            page.save_button.click()
        shown.assert_called_once()
        self.assertEqual(apple_signing.general(self.general), {})

    def test_reset_returns_a_project_to_the_general_setting(self):
        apple_signing.save_general(team='TEAM000001', path=self.general)
        page = self.page()
        page.table.selectRow(0)
        self.assertFalse(page.reset_button.isEnabled())
        page.table.selectRow(1)
        self.assertTrue(page.reset_button.isEnabled())
        with mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            page.reset_button.click()
        self.assertEqual(self.cells(page)[1][:3], ['Own', 'TEAM000001', 'Manager general setting'])


if __name__ == '__main__':
    unittest.main()
