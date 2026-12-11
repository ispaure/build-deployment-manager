# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Manager-wide accounts and test machines that project settings pick from."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtWidgets import QApplication

from build_manager.settings import SettingsStore
from build_manager import shared_resources


WINDOWS = '06cb6c74-b519-4d86-93a5-217e38e2bbd8'


class SharedResourcesTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = SettingsStore(self.root / 'manager')
        self.outside = self.root / 'downloads'
        self.outside.mkdir()

    def tearDown(self):
        self.directory.cleanup()

    def test_projects_pick_accounts_and_machines_by_conventional_field(self):
        auth, key = self.outside / 'auth.json', self.outside / 'AuthKey_ABC.p8'
        auth.write_text('{}'); key.write_text('key')
        self.store.save_account_reference('ASC', provider='testflight', kind='protected-file',
                                          reference=str(auth), key=str(key))
        self.store.save_account_reference('Firebase', provider='firebase', kind='firebase-cli',
                                          reference='firebase-cli', project_id='my-project-12345')
        self.store.save_machine('Windows', kind='windows', uuid='{' + WINDOWS + '}')
        values = self.store.read()
        pick = lambda field: shared_resources.choices(values, shared_resources.shared_source(field))
        self.assertEqual(pick('auth.testflight_reference'), [('ASC', str(auth))])
        self.assertEqual(pick('auth.key_reference'), [('ASC', str(key))])
        self.assertEqual(pick('firebase.project_id'), [('Firebase', 'my-project-12345')])
        self.assertEqual(pick('vm.windows'), [('Windows', WINDOWS)])
        self.assertEqual(pick('vm.fedora'), [])
        self.assertEqual(shared_resources.shared_source('custom', {'shared': 'machines:linux:uuid'}),
                         ('machines', 'linux', 'uuid'))
        self.store.remove_machine('Windows')
        self.assertEqual(self.store.read()['machines'], {})

    def test_invalid_machines_and_account_fields_are_refused(self):
        for row in (dict(kind='mac', uuid=WINDOWS), dict(kind='linux', uuid='not-a-uuid')):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.store.save_machine('bad', **row)
        with self.assertRaisesRegex(ValueError, 'Unsupported account fields'):
            self.store.save_account_reference('GitHub', provider='github', kind='environment-name',
                                              reference='GH_TOKEN', project_id='my-project-12345')

    def test_imported_credentials_stay_private_and_never_overwrite(self):
        key = self.outside / 'AuthKey_ABC.p8'
        key.write_text('key')
        stored = shared_resources.import_credential(key, 'testflight', 'Team (ABC)', self.root / 'manager')
        self.assertEqual(stored.parent, self.root / 'manager/credentials/app-store-connect/Team-ABC')
        self.assertEqual(stored.read_text(), 'key')
        self.assertEqual(os.stat(stored).st_mode & 0o777, 0o600)
        self.assertEqual(shared_resources.import_credential(key, 'testflight', 'Team (ABC)', self.root / 'manager'), stored)
        key.write_text('other')
        with self.assertRaisesRegex(ValueError, 'different file'):
            shared_resources.import_credential(key, 'testflight', 'Team (ABC)', self.root / 'manager')


class SharedPickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_manager_settings_lists_shared_machines(self):
        from types import SimpleNamespace
        from build_manager.application_settings_ui import ApplicationSettingsDialog
        with TemporaryDirectory() as directory:
            SettingsStore(directory).save_machine('Windows', kind='windows', uuid=WINDOWS)
            dialog = ApplicationSettingsDialog(SimpleNamespace(registry=SimpleNamespace(directory=Path(directory))),
                                               worker_directory=Path(directory) / 'resources', page='Test machines')
            self.assertEqual(dialog.windowTitle(), 'Manager settings')
            self.assertEqual(dialog.tabs.tabText(dialog.tabs.currentIndex()), 'Test machines')
            page = dialog.tabs.currentWidget()
            self.assertEqual(page.table.item(0, 0).text(), 'Windows')
            dialog.close()


if __name__ == '__main__':
    unittest.main()
