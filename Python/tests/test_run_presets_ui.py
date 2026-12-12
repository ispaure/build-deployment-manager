# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Private project choices and named presets survive manager recreation."""
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from build_manager.app import ManagerWindow
from build_manager.registry import Registry
import test_recipient_ui


class RunPresetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def flush_selections(self, window):
        for _ in range(200):
            if window.selection_store.flush() and not window.selection_store.callbacks:
                return
            QTest.qWait(10)
        self.fail('Remembered selections and preset writes did not settle.')

    def test_project_suggestions_restore_integrated_platforms_and_delivery(self):
        from build_manager.ui import ManagerPanel
        with TemporaryDirectory() as directory:
            project = test_recipient_ui.RecipientUITests.project(self, Path(directory))
            project.platforms = ('android', 'ios')
            project.backend_options = lambda target, operation: ('Local',)
            project.workflow_presets = {
                'Both': dict(goal='validate', selected_platforms=['android', 'ios']),
                'Phone': dict(goal='deliver', selected_platforms=['android'],
                              selected_destinations=['phones'], run_overrides={'phones': '["phone-1"]'}),
                'Unavailable': dict(goal='validate', selected_platforms=['ios'],
                                    platform_backends={'ios': 'Unavailable'}),
                'Legacy': dict(platform='ios', operation='Test', backend='Local'),
            }
            panel = ManagerPanel(project)
            try:
                self.assertTrue(panel.select_preset('Phone'), panel.preset_error)
                self.assertEqual(panel.choices()['selected_destinations'], ['phones'])
                self.assertEqual(panel.run_fields.controls['phones'].text(), '["phone-1"]')
                self.assertTrue(panel.select_preset('Both'), panel.preset_error)
                selected = panel.choices()
                self.assertEqual(selected['goal'], 'validate')
                self.assertEqual(set(selected['selected_platforms']), {'android', 'ios'})
                self.assertEqual(selected['selected_destinations'], [])
                self.assertFalse(panel.select_preset('Unavailable'))
                self.assertIn('unavailable', panel.preset_error)
                self.assertTrue(panel.select_preset('Legacy'), panel.preset_error)
                self.assertEqual(panel.choices()['goal'], 'advanced')
            finally:
                panel.close()

    def test_restart_presets_and_late_defaults_preserve_specific_devices(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            registry = Registry(root / 'private')
            for name in ('one', 'two'):
                checkout = root / name
                checkout.mkdir()
                (checkout / 'build-project.json').write_text(json.dumps(dict(schema=1, adapter_api=1,
                    project_id=name, name=name, interpreter='.venv/bin/python', bridge='bridge.py',
                    capabilities=dict(platforms=['android'], operations=['Test']))))
                registry.add(checkout)
            key = registry.read()['selected']
            def bridge(store, selected):
                project = test_recipient_ui.RecipientUITests.project(self, root)
                project.row = store.read()['projects'][selected]
                project.run_options = {'verbose': dict(label='Verbose', default=False)}
                return project
            with patch('build_manager.app.ProjectBridge', side_effect=bridge):
                window = ManagerWindow(registry)
                panel = window.panel
                try:
                    panel.goal.setCurrentIndex(panel.goal.findData('deliver'))
                    panel.platform_checks['android'].setChecked(True)
                    panel.destination_checks['phones'].setChecked(True)
                    picker = panel.run_fields.controls['phones']
                    picker.set_choices([dict(id='phone-1', label='Phone')])
                    picker.items.item(0).setCheckState(Qt.CheckState.Checked)
                    panel.build_override.setValue(42)
                    panel.run_controls['verbose'].setChecked(True)
                    panel.revision.setText('HEAD')
                    expected = panel.choices()
                    self.assertEqual(expected['run_overrides'], {'phones': '["phone-1"]'})
                    panel.run_fields.results.put(({}, None))
                    panel.run_fields.loaded()
                    with patch('build_manager.presets_ui.QInputDialog.getText', return_value=('Phones', True)):
                        window.preset_actions['Save as new preset…'].trigger()
                    self.flush_selections(window)
                    self.assertIn('Phones', registry.read()['projects'][key]['presets'])
                    picker.items.item(0).setCheckState(Qt.CheckState.Unchecked)
                    window.preset_actions['Reset overrides'].trigger()
                    self.flush_selections(window)
                    self.assertEqual(panel.choices(), expected)
                    self.assertIsNone(panel.plan)
                    self.assertFalse(panel.start.isEnabled())
                finally:
                    window.close()
                    self.app.processEvents()
                window = ManagerWindow(Registry(registry.directory))
                try:
                    panel = window.panel
                    self.assertEqual(panel.choices(), expected)
                    self.assertEqual(window.saved_presets.currentData(), 'Phones')
                    self.assertTrue(panel.preset_note.isHidden())
                    panel.run_fields.results.put(({'phones': '["tablet-1"]'}, None))
                    panel.run_fields.loaded()
                    panel.run_fields.controls['phones'].set_choices([dict(id='tablet-1', label='Tablet')])
                    self.assertEqual(panel.run_fields.controls['phones'].text(), '["phone-1"]')
                    window.projects.setCurrentIndex(1)
                    self.assertEqual(window.saved_presets.count(), 1)
                    self.assertEqual(window.panel.run_fields.controls['phones'].text(), '[]')
                    window.projects.setCurrentIndex(0)
                    self.assertEqual(window.panel.run_fields.controls['phones'].text(), '["phone-1"]')
                    window.saved_presets.setCurrentIndex(window.saved_presets.findData('Phones'))
                    window.preset_actions['Delete preset'].trigger()
                    self.flush_selections(window)
                    self.assertEqual(registry.read()['projects'][key]['presets'], {})
                    self.assertFalse((root / 'one' / 'registry.json').exists())
                    if os.name != 'nt':
                        self.assertEqual(registry.path.stat().st_mode & 0o777, 0o600)
                finally:
                    window.close()
                    self.app.processEvents()

    def test_presets_reject_invalid_values_and_secrets(self):
        with TemporaryDirectory() as directory:
            store = Registry(directory)
            store.mutate(lambda data: data['projects'].update(example=dict(root=directory,
                project_id='example', name='Example', descriptor='digest')))
            for choices in ({'build_override': True}, {'run_options': {'verbose': 'yes'}},
                            {'run_overrides': {'notes': 'Bearer synthetic-secret'}}, {'unknown': 'x'}):
                with self.assertRaises(ValueError):
                    store.save_preset('example', 'Invalid', choices)
            store.save_selections('example', {'revision': 'HEAD'})
            store.save_preset('example', 'Legacy-compatible', {'revision': 'HEAD'})
            self.assertEqual(store.read()['projects']['example']['selections'], {'revision': 'HEAD'})

    def test_reopen_recognizes_sparse_preset_and_tracks_its_explicit_choices(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'build-project.json').write_text(json.dumps(dict(schema=1, adapter_api=1,
                project_id='example', name='Example', interpreter='.venv/bin/python', bridge='bridge.py',
                capabilities=dict(platforms=['android'], operations=['Test']))))
            registry = Registry(root / 'private')
            key = registry.add(root)
            choices = dict(goal='deliver', revision='HEAD', selected_platforms=['android'],
                selected_destinations=['phones'], platform_backends={'android': 'local'},
                run_overrides={'phones': '["phone-1"]'})
            registry.save_preset(key, 'Phones', choices)
            def bridge(store, selected):
                project = test_recipient_ui.RecipientUITests.project(self, root)
                project.row = store.read()['projects'][selected]
                project.run_options = {'verbose': dict(label='Verbose', default=False)}
                return project
            with patch('build_manager.app.ProjectBridge', side_effect=bridge):
                window = ManagerWindow(registry)
                try:
                    window.saved_presets.setCurrentIndex(window.saved_presets.findData('Phones'))
                    self.assertTrue(window.panel.preset_note.isHidden())
                    self.flush_selections(window)
                finally:
                    window.close()
                    self.app.processEvents()
                window = ManagerWindow(Registry(registry.directory))
                try:
                    self.assertEqual(window.saved_presets.currentData(), 'Phones')
                    self.assertTrue(window.panel.preset_note.isHidden())
                    window.panel.revision.setText('another-revision')
                    self.assertFalse(window.panel.preset_note.isHidden())
                    self.assertEqual(registry.read()['projects'][key]['presets']['Phones'], choices)
                    window.panel.run_fields.results.put(({}, None))
                    window.panel.run_fields.loaded()
                    with patch('build_manager.presets_ui.QInputDialog.getText', return_value=(' Phones ', True)):
                        window.preset_actions['Save as new preset…'].trigger()
                    self.flush_selections(window)
                    self.assertIn('already exists', window.panel.status.text())
                    self.assertEqual(registry.read()['projects'][key]['presets']['Phones'], choices)
                    with patch('build_manager.presets_ui.QMessageBox.question',
                               return_value=QMessageBox.StandardButton.No):
                        window.preset_actions['Save changes to selected preset…'].trigger()
                    self.assertEqual(registry.read()['projects'][key]['presets']['Phones'], choices)
                    with patch('build_manager.presets_ui.QMessageBox.question',
                               return_value=QMessageBox.StandardButton.Yes):
                        window.preset_actions['Save changes to selected preset…'].trigger()
                    self.flush_selections(window)
                    self.assertEqual(registry.read()['projects'][key]['presets']['Phones'],
                                     dict(choices, revision='another-revision'))
                    self.assertTrue(window.panel.preset_note.isHidden())
                finally:
                    window.close()
                    self.app.processEvents()

    def test_reopen_matches_older_preset_with_new_inherited_run_field(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'build-project.json').write_text(json.dumps(dict(schema=1, adapter_api=1,
                project_id='example', name='Example', interpreter='.venv/bin/python', bridge='bridge.py',
                capabilities=dict(platforms=['android'], operations=['Test']))))
            registry = Registry(root / 'private')
            key = registry.add(root)
            added_fields = []
            def bridge(store, selected):
                project = test_recipient_ui.RecipientUITests.project(self, root)
                project.row = store.read()['projects'][selected]
                project.run_fields += added_fields
                return project
            with patch('build_manager.app.ProjectBridge', side_effect=bridge):
                window = ManagerWindow(registry)
                try:
                    window.panel.run_fields.results.put(({}, None))
                    window.panel.run_fields.loaded()
                    with patch('build_manager.presets_ui.QInputDialog.getText', return_value=('Phones', True)):
                        window.preset_actions['Save as new preset…'].trigger()
                    self.flush_selections(window)
                finally:
                    window.close()
                    self.app.processEvents()
                added_fields.append(dict(id='connection', label='Connection', kind='choice',
                    destinations=['phones'], options={'usb': 'USB', 'wifi': 'Wi-Fi'}, default='usb'))
                window = ManagerWindow(Registry(registry.directory))
                try:
                    panel = window.panel
                    self.assertEqual(window.saved_presets.currentData(), 'Phones')
                    self.assertTrue(panel.preset_note.isHidden())
                    while not panel.run_fields.results.empty():
                        panel.run_fields.loaded()
                    panel.run_fields.results.put(({'connection': 'wifi'}, None))
                    panel.run_fields.loaded()
                    self.assertEqual(panel.run_fields.controls['connection'].text(), 'wifi')
                    self.assertEqual(window.saved_presets.currentData(), 'Phones')
                    self.assertTrue(panel.preset_note.isHidden())
                    panel.run_fields.controls['connection'].setText('usb')
                    self.assertFalse(panel.preset_note.isHidden())
                    self.flush_selections(window)
                    self.assertEqual(registry.read()['projects'][key]['selections']['run_overrides']['connection'], 'usb')
                finally:
                    window.close()
                    self.app.processEvents()
                window = ManagerWindow(Registry(registry.directory))
                try:
                    self.assertIsNone(window.saved_presets.currentData())
                    self.assertEqual(window.panel.run_fields.controls['connection'].text(), 'usb')
                finally:
                    window.close()
                    self.app.processEvents()

    def test_sparse_preset_inherits_new_workflow_option_until_overridden(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'build-project.json').write_text(json.dumps(dict(schema=1, adapter_api=1,
                project_id='example', name='Example', interpreter='.venv/bin/python', bridge='bridge.py',
                capabilities=dict(platforms=['android'], operations=['Test']))))
            registry = Registry(root / 'private')
            key = registry.add(root)
            registry.save_preset(key, 'Older', dict(goal='deliver', revision='HEAD',
                selected_platforms=['android'], selected_destinations=['phones']))
            def bridge(store, selected):
                project = test_recipient_ui.RecipientUITests.project(self, root)
                project.row = store.read()['projects'][selected]
                project.run_fields.append(dict(id='reuse', label='Reuse', kind='choice',
                    options={'on': 'On', 'off': 'Off'}, default='on', workflow_option=True))
                return project
            with patch('build_manager.app.ProjectBridge', side_effect=bridge):
                window = ManagerWindow(registry)
                try:
                    window.saved_presets.setCurrentIndex(window.saved_presets.findData('Older'))
                    self.assertTrue(window.panel.preset_note.isHidden())
                    control = window.panel.run_fields.controls['reuse']
                    control.setText('off')
                    self.assertFalse(window.panel.preset_note.isHidden())
                    control.setText('on')
                    self.assertTrue(window.panel.preset_note.isHidden())
                finally:
                    window.close()
                    self.app.processEvents()
