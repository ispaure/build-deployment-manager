# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Manager-wide accounts and test machines that project settings pick from."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtWidgets import QApplication, QFormLayout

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

    def test_tester_groups_and_account_companions_come_from_the_chosen_account(self):
        from build_manager.shared_resources import (SHARED_COMPANIONS, companion_values, choices,
                                                    shared_source, validate_account_extras)
        values = {'accounts': {
            'Firebase': dict(provider='firebase', groups=['Friends', 'qa-team']),
            'Other Firebase': dict(provider='firebase', groups=['Friends']),
            'GitHub token': dict(provider='github', reference='GH_TOKEN', kind='environment-name'),
            'GitHub helper': dict(provider='github', reference='work', kind='credential-helper')}}
        # Each group is offered once across accounts of the provider.
        self.assertEqual(choices(values, shared_source('firebase.group')), [('Friends', 'Friends'), ('qa-team', 'qa-team')])
        for groups in (['Friends', 'Friends'], [' '], 'Friends'):
            with self.assertRaises(ValueError):
                validate_account_extras('firebase', {'groups': groups})
        companions = SHARED_COMPANIONS['auth.github_reference']
        source = shared_source('auth.github_reference')
        self.assertEqual(companion_values(values, source, 'work', companions), {'auth.github_kind': 'credential-helper'})
        self.assertEqual(companion_values(values, source, 'GH_TOKEN', companions), {'auth.github_kind': 'environment-name'})
        self.assertEqual(companion_values(values, source, '', companions), {})

    def test_accounts_page_groups_accounts_by_service_with_details(self):
        from build_manager.manager_settings_ui import AccountsPage
        self.store.save_account_reference('Firebase main', provider='firebase', reference='firebase-cli',
                                          kind='firebase-cli', project_id='my-project-12345', groups=['Friends'])
        page = AccountsPage(self.store)
        try:
            headings = [page.tree.topLevelItem(i).text(0) for i in range(page.tree.topLevelItemCount())]
            self.assertEqual(headings, ['App Store Connect', 'Firebase', 'Google Play', 'GitHub'])
            # Services without an account offer to add one; the account itself is selected.
            self.assertEqual(page.selected_key(), 'Firebase main')
            facts = {page.facts.itemAt(row, QFormLayout.ItemRole.LabelRole).widget().text():
                     page.facts.itemAt(row, QFormLayout.ItemRole.FieldRole).widget().text()
                     for row in range(page.facts.rowCount())}
            self.assertEqual(facts['Tester groups'], 'Friends')
            self.assertEqual(facts['Firebase project'], 'my-project-12345')
            add = next(item for item in page.items() if item.text(0) == 'Add GitHub account…')
            page.tree.setCurrentItem(add)
            self.assertEqual(page.selected_service(), 'github')
            self.assertFalse(page.edit_button.isVisibleTo(page))
            self.assertTrue(page.add_here.isVisibleTo(page))
        finally:
            page.close()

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


    def test_shared_picker_names_entries_and_sends_new_ones_to_manager_settings(self):
        from PySide6.QtWidgets import QLineEdit, QPushButton, QWidget
        from build_manager.settings_ui import SharedPicker
        host = QWidget()
        control, browse = QLineEdit(WINDOWS, host), QPushButton('Locate…', host)
        added = []
        picker = SharedPicker(control, ('machines', 'windows', 'uuid'), [('Windows', WINDOWS)], 'Automatic',
                              'Windows test machine', added.append)
        picker.setParent(host)
        picker.attach([control, browse])
        host.show(); self.app.processEvents()
        # The raw UUID never shows; the dropdown is the whole control.
        self.assertEqual(picker.currentText(), 'Windows')
        self.assertFalse(control.isVisible()); self.assertFalse(browse.isVisible())
        items = [picker.itemText(i) for i in range(picker.count()) if picker.itemText(i)]
        self.assertEqual(items, ['Windows', 'Automatic', 'Add in Manager settings…'])
        picker.showPopup(); self.app.processEvents()
        self.assertTrue(picker.view().isVisible())  # Opens even with a single Manager entry.
        picker.hidePopup()
        picker.chosen(picker.findText('Automatic'))
        self.assertEqual(control.text(), '')
        picker.chosen(picker.findText('Add in Manager settings…'))
        self.assertEqual(added, [picker])
        self.assertEqual(control.text(), '')
        self.assertEqual(picker.currentText(), 'Automatic')
        control.setText('11111111-2222-3333-4444-555555555555')
        self.assertTrue(picker.currentText().startswith('Not in Manager settings · '))
        picker.set_options([('Windows', WINDOWS), ('Spare', '11111111-2222-3333-4444-555555555555')])
        self.assertEqual(picker.currentText(), 'Spare')
        self.assertFalse(control.isVisible())
        host.close()

if __name__ == '__main__':
    unittest.main()
