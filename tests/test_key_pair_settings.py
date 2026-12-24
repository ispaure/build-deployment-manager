# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""An App Store Connect key file and the account file naming its key ID must be one key."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from build_manager.app_store_connect import KEY_FIELD, REFERENCE_FIELD, key_file_id, key_pair_problem

OURS, OTHER, ISSUER = 'AAAAAAAAA1', 'BBBBBBBBB2', '00000000-0000-0000-0000-000000000000'


class KeyPairTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for key_id in (OURS, OTHER):
            (self.root / f'AuthKey_{key_id}.p8').write_text('not a real key\n')
        self.reference = self.account(OURS, f'AuthKey_{OURS}.p8')

    def account(self, key_id, key_file, name='account.json'):
        path = self.root / name
        path.write_text(json.dumps(dict(key_id=key_id, issuer_id=ISSUER, key_path=str(self.root / key_file))))
        return str(path)

    def test_key_file_names_say_their_key_id_or_nothing(self):
        self.assertEqual(key_file_id(f'/x/AuthKey_{OURS}.p8'), OURS)
        self.assertEqual(key_file_id('/x/team-key.p8'), '')
        self.assertEqual(key_file_id(''), '')

    def test_a_key_file_for_another_key_id_is_a_problem_with_its_fix(self):
        problem = key_pair_problem(self.reference, str(self.root / f'AuthKey_{OTHER}.p8'))
        self.assertIn(f'{KEY_FIELD} is AuthKey_{OTHER}.p8, the private key for key ID {OTHER}', problem)
        self.assertIn(f'{REFERENCE_FIELD} (account.json) is for key ID {OURS}', problem)
        self.assertIn(f'Clear {KEY_FIELD}', problem)
        self.assertIn(f'or choose AuthKey_{OURS}.p8', problem)

    def test_matching_unknown_or_absent_pairs_are_fine(self):
        self.assertEqual(key_pair_problem(self.reference, str(self.root / f'AuthKey_{OURS}.p8')), '')
        self.assertEqual(key_pair_problem(self.reference, ''), '')
        self.assertEqual(key_pair_problem(self.reference, str(self.root / 'renamed.p8')), '')  # can't tell
        self.assertEqual(key_pair_problem('', str(self.root / f'AuthKey_{OTHER}.p8')), '')
        self.assertEqual(key_pair_problem(str(self.root / 'missing.json'), str(self.root / f'AuthKey_{OTHER}.p8')), '')

    def test_an_account_file_whose_own_key_path_is_another_key_is_a_problem(self):
        broken = self.account(OURS, f'AuthKey_{OTHER}.p8', name='broken.json')
        problem = key_pair_problem(broken)
        self.assertIn(f'broken.json names key ID {OURS} but its key_path is AuthKey_{OTHER}.p8', problem)
        self.assertIn(f'Point key_path at AuthKey_{OURS}.p8', problem)


class SettingsScreenTests(unittest.TestCase):
    """The settings screen shows the problem under the key field, and clears it when fixed."""

    def test_the_problem_shows_under_the_key_field_and_follows_edits(self):
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from build_manager.settings_ui import SettingsDialog, control_value
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for key_id in (OURS, OTHER):
                (root / f'AuthKey_{key_id}.p8').write_text('not a real key\n')
            reference = root / 'account.json'
            reference.write_text(json.dumps(dict(key_id=OURS, issuer_id=ISSUER, key_path=str(root / f'AuthKey_{OURS}.p8'))))
            rows = {REFERENCE_FIELD: dict(value=str(reference), kind='reference', origin='Project profile'),
                    KEY_FIELD: dict(value=str(root / f'AuthKey_{OTHER}.p8'), kind='reference', origin='Project profile')}

            class Project:
                root = 'fixture'
                def load_settings(self, cancelled=None):
                    return rows

            dialog = SettingsDialog(Project())
            dialog.show()
            for _ in range(200):
                if not dialog.busy:
                    break
                QTest.qWait(10)
            label = dialog.problem_labels[KEY_FIELD]
            self.assertTrue(label.isVisibleTo(dialog))
            self.assertIn(f'the private key for key ID {OTHER}', label.text())
            self.assertFalse(dialog.problem_labels[REFERENCE_FIELD].isVisibleTo(dialog))
            control = dialog.controls[KEY_FIELD]
            control.setText(str(root / f'AuthKey_{OURS}.p8'))
            self.assertEqual(control_value(control), str(root / f'AuthKey_{OURS}.p8'))
            self.assertFalse(label.isVisibleTo(dialog))
            control.setText('')
            self.assertFalse(label.isVisibleTo(dialog))
            dialog.dirty = False
            dialog.reject()
            app.processEvents()


class CheckProjectTests(unittest.TestCase):
    def test_check_project_warns_with_the_problem_and_its_fix(self):
        import sys
        from unittest import mock
        from build_manager.bridge import ProjectBridge
        from build_manager.onboarding import probe_adapter, scaffold
        from build_manager.registry import Registry
        with TemporaryDirectory() as temp:
            root = Path(temp) / 'checkout'
            root.mkdir()
            scaffold(root, 'Example', 'org.example.keys', [sys.executable, '-c', 'print(1)'])
            registry = Registry(Path(temp) / 'registry')
            registry.add(root)
            for key_id in (OURS, OTHER):
                (Path(temp) / f'AuthKey_{key_id}.p8').write_text('not a real key\n')
            reference = Path(temp) / 'account.json'
            reference.write_text(json.dumps(dict(key_id=OURS, issuer_id=ISSUER,
                                                 key_path=str(Path(temp) / f'AuthKey_{OURS}.p8'))))
            rows = {REFERENCE_FIELD: dict(value=str(reference)), KEY_FIELD: dict(value=str(Path(temp) / f'AuthKey_{OTHER}.p8'))}
            real = ProjectBridge.call

            def call(bridge, action, **request):
                return dict(rows) if action == 'settings' else real(bridge, action, **request)
            with mock.patch.object(ProjectBridge, 'call', call):
                result = probe_adapter(registry, prepare_plan_matrix=False)
            self.assertEqual(result['settings_problems'][0]['field'], KEY_FIELD)
            self.assertIn(f'the private key for key ID {OTHER}', result['settings_problems'][0]['message'])
            self.assertIn('Settings: auth.key_reference is', result['message'])
            self.assertEqual(result['status'], 'not_checked')
            rows[KEY_FIELD] = dict(value='')
            with mock.patch.object(ProjectBridge, 'call', call):
                self.assertNotIn('settings_problems', probe_adapter(registry, prepare_plan_matrix=False))


if __name__ == '__main__':
    unittest.main()
