# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Project disk space is split into Git, saved runs, other tmp files and the checkout."""
import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from build_manager.project_space import (DEFAULTS, RECORDED, UNOWNED, chart_data, project_space,
                                         shared_locations, simulator_space)

DEFAULT = '11111111-0000-0000-0000-000000000001'
WATCH = '11111111-0000-0000-0000-000000000002'
RECORDED_UDID = '22222222-0000-0000-0000-000000000001'
PENDING = '22222222-0000-0000-0000-000000000002'
HAND_MADE = '33333333-0000-0000-0000-000000000001'


class ProjectSpaceTests(unittest.TestCase):
    def test_categories_do_not_double_count_and_links_are_not_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / 'project'
            for relative, size in (('.git/objects/pack', 4000), ('tmp/build-manager/runs/one/result.json', 3000),
                                   ('tmp/cache/blob', 5000), ('src/main.py', 2000)):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'x' * size)
            outside = Path(directory) / 'tools'
            outside.mkdir()
            (outside / 'tool').write_bytes(b'x' * 6000)
            os.symlink(outside, root / 'src' / 'link')
            project, elsewhere = project_space(root, run_roots=[root / 'tmp/build-manager/runs'],
                                               outside=[('Tools', outside, 'cache')])
            parts = {part.label: part for part in project.children}
            self.assertEqual(list(parts), ['Git history', 'Saved runs', 'Other tmp files', 'Checkout files'])
            self.assertEqual(project.size, sum(part.size for part in parts.values()))
            self.assertEqual([child.label for child in parts['Saved runs'].children], ['tmp/build-manager/runs'])
            self.assertNotIn('build-manager', [child.label for child in parts['Other tmp files'].children])
            # The link is counted as a link, not as the 6 KB folder it points to.
            self.assertLess(parts['Checkout files'].size, 6000)
            self.assertEqual([node.label for node in elsewhere.children], ['Tools'])
            self.assertGreaterEqual(elsewhere.size, 6000)
            items, nodes, totals, key = chart_data(project)
            self.assertEqual(len(items), 4)
            self.assertEqual(totals[key], project.size)
            self.assertTrue(all(child in totals for child, _ in items))
            self.assertEqual([size for _, size in items], sorted((size for _, size in items), reverse=True))


class SimulatorSpaceTests(unittest.TestCase):
    def device_set(self, root):
        devices = Path(root) / 'Devices'
        devices.mkdir()
        (devices / 'device_set.plist').write_bytes(plistlib.dumps(dict(
            Version=2, DefaultDevices={'com.apple.CoreSimulator.SimRuntime.iOS-27-3': {'iPhone': DEFAULT}},
            DevicePairs={'pair': dict(active=True, companion=DEFAULT, gizmo=WATCH)})))
        for udid, name, data, dead in ((DEFAULT, 'iPhone 17', 1000, 9000), (WATCH, 'Apple Watch', 1000, 0),
                                       (RECORDED_UDID, 'NOLF-evidence-1', 2000, 0),
                                       (PENDING, 'NOLF-evidence-2', 2000, 0),
                                       (HAND_MADE, 'Portal 2 Client Check', 5000, 4000)):
            folder = devices / udid
            (folder / 'data').mkdir(parents=True)
            (folder / 'device.plist').write_bytes(plistlib.dumps(dict(
                UDID=udid, name=name, runtime='com.apple.CoreSimulator.SimRuntime.iOS-27-3')))
            (folder / 'data' / 'app.bin').write_bytes(b'x' * data)
            if dead:
                copies = folder / 'data/Library/Caches/com.apple.containermanagerd/Dead/copy'
                copies.mkdir(parents=True)
                (copies / 'app.bin').write_bytes(b'x' * dead)
        return devices

    def test_unowned_simulators_are_listed_with_size_and_dead_app_copies(self):
        records = [dict(id='a', udid=RECORDED_UDID.lower(), name='NOLF-evidence-1', project='NOLF'),
                   dict(id='b', udid=None, name='NOLF-evidence-2', project_id='fixture.nolf')]
        with tempfile.TemporaryDirectory() as directory, \
                patch('subprocess.Popen', side_effect=AssertionError('the space view never runs simctl')):
            devices = self.device_set(directory)
            node = simulator_space(devices, records=records)
        groups = {group.label: group for group in node.children}
        self.assertEqual([child.label for child in groups[UNOWNED].children], ['Portal 2 Client Check'])
        self.assertEqual(sorted(child.label for child in groups[DEFAULTS].children), ['Apple Watch', 'iPhone 17'])
        self.assertEqual(sorted(child.label for child in groups[RECORDED].children),
                         ['NOLF-evidence-1 · NOLF', 'NOLF-evidence-2 · fixture.nolf'])
        hand_made = groups[UNOWNED].children[0]
        self.assertEqual(hand_made.path, str(devices / HAND_MADE))
        self.assertGreaterEqual(hand_made.size, 9000)
        dead = next(child for child in hand_made.children if child.label == 'Dead app copies')
        self.assertGreaterEqual(dead.size, 4000)
        self.assertTrue(dead.path.endswith('com.apple.containermanagerd/Dead'))
        self.assertIn('in dead app copies', hand_made.note)
        # Dead copies are inside the simulator, never counted twice.
        self.assertEqual(hand_made.size, sum(child.size for child in hand_made.children))
        self.assertEqual(node.size, sum(group.size for group in node.children))
        self.assertIn('1 unowned simulator', node.warning)
        self.assertIn('dead app copies', groups[DEFAULTS].note)
        self.assertNotIn('dead app copies', groups[RECORDED].note)

    def test_unreadable_ledger_shows_every_non_default_simulator_as_unowned(self):
        with tempfile.TemporaryDirectory() as directory:
            devices = self.device_set(directory)
            with patch('build_manager.simulator_ledger.ledger_directory', return_value=Path(directory) / 'ledger'):
                (Path(directory) / 'ledger').mkdir()
                (Path(directory) / 'ledger' / 'ledger.json').write_text('broken')
                node = simulator_space(devices)
        groups = {group.label: group for group in node.children}
        self.assertEqual(len(groups[UNOWNED].children), 3)
        self.assertIn('could not be read', node.note)

    def test_shared_locations_measure_simulators_and_caches_without_a_device_set(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch('build_manager.storage_inventory.config_directory', return_value=Path(directory) / 'manager'):
            home = Path(directory)
            labels = [label for label, _, _ in shared_locations(home)]
            self.assertEqual(labels[:2], ['iOS simulators (shared)', 'Android emulators (shared)'])
            self.assertIn('Xcode DerivedData (shared)', labels)
            self.assertIn('iOS DeviceSupport (shared)', labels)
            self.assertIn('Gradle caches (shared)', labels)
            self.assertIn("Manager's storage index", labels)
            (home / '.gradle').mkdir()
            (home / '.gradle' / 'cache.bin').write_bytes(b'x' * 3000)
            root = home / 'project'
            root.mkdir()
            self.device_set(home / 'project')  # not under home/Library: no simulators are found
            _, elsewhere = project_space(root, outside=shared_locations(home))
            self.assertEqual([node.label for node in elsewhere.children], ['Gradle caches (shared)'])
            (home / 'Library/Developer/CoreSimulator').mkdir(parents=True)
            os.rename(root / 'Devices', home / 'Library/Developer/CoreSimulator/Devices')
            with patch('build_manager.project_space._ledger_records', return_value=([], '')):
                _, elsewhere = project_space(root, outside=shared_locations(home))
            simulators = elsewhere.children[[node.label for node in elsewhere.children].index('iOS simulators (shared)')]
            self.assertEqual(simulators.note.split(' · ')[0], '5 simulators')
            self.assertIn('unowned', simulators.warning)


if __name__ == '__main__':
    unittest.main()
