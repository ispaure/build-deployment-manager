"""The free-space floor before a command capture applies retention, then refuses."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from build_manager import disk_guard
from build_manager.scheduler import configure, machine_settings


class Project:
    def __init__(self, results, *, frees=0, name='Example'):
        self.results_directory = Path(results)
        self.row = dict(name=name)
        self.calls = []
        self.frees = frees

    def supports_action(self, action):
        return action == 'storage_retention'

    def call(self, action, **values):
        self.calls.append((action, values.get('apply')))
        Free.amount += self.frees
        return dict(status='passed', removed=['x'] * bool(self.frees), skipped=[])


class Free:
    amount = 0


class DiskGuardTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        free = patch('build_manager.disk_guard.free_bytes', side_effect=lambda path: Free.amount)
        free.start()
        self.addCleanup(free.stop)

    def test_above_the_floor_nothing_runs(self):
        Free.amount = 200 * disk_guard.GB
        project = Project(self.folder)
        self.assertIsNone(disk_guard.ensure(project, floor=100 * disk_guard.GB))
        self.assertEqual(project.calls, [])

    def test_under_the_floor_retention_applies_and_a_freed_volume_proceeds(self):
        Free.amount = 50 * disk_guard.GB
        project = Project(self.folder, frees=60 * disk_guard.GB)
        result = disk_guard.ensure(project, floor=100 * disk_guard.GB)
        self.assertEqual(project.calls, [('storage_retention', True)])
        self.assertIn('Example: removed 1', result['freed_by'])

    def test_still_under_the_floor_refuses_and_says_what_was_tried(self):
        Free.amount = 50 * disk_guard.GB
        project = Project(self.folder)
        with self.assertRaisesRegex(ValueError, r'Only 50 GB is free.*floor before a source capture is 100 GB'
                                                r'.*Example: removed 0.*min_free_gb'):
            disk_guard.ensure(project, floor=100 * disk_guard.GB)

    def test_a_zero_floor_is_off(self):
        Free.amount = 0
        project = Project(self.folder)
        self.assertIsNone(disk_guard.ensure(project, floor=0))
        self.assertEqual(project.calls, [])

    def test_the_floor_is_a_machine_setting(self):
        self.assertEqual(machine_settings(self.folder)['admission']['min_free_gb'], 100)
        configure(directory=self.folder, admission={'min_free_gb': 40})
        self.assertEqual(disk_guard.floor_bytes(self.folder), 40 * disk_guard.GB)
        with self.assertRaises(ValueError):
            configure(directory=self.folder, admission={'min_free_gb': -1})


if __name__ == '__main__':
    unittest.main()
