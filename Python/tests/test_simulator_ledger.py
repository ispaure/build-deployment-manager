# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Simulators made through AppleSimulators are recorded before create and forgotten after delete."""
import json
from pathlib import Path
import plistlib
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixture_directory import TemporaryDirectory

from build_manager.apple_simulators import AppleSimulators
from build_manager.simulator_ledger import SimulatorLedger

DEVICE = '0000AAAA-0000-0000-0000-000000000001'
NAME = 'Fixture-evidence-1'


class FakeSimctl:
    """Answers simctl like the real tool for one device; records every call and the ledger at that moment."""

    def __init__(self, ledger, *, create='ok'):
        self.ledger, self.create, self.calls, self.devices = ledger, create, [], []

    def __call__(self, argv, **kwargs):
        verb = argv[2]
        self.calls.append((verb, [dict(row) for row in self.ledger.records()]))
        if verb == 'create':
            if self.create == 'fail':
                return SimpleNamespace(returncode=1, stdout='', stderr='Invalid device type')
            if self.create == 'timeout':
                raise subprocess.TimeoutExpired(argv, 60)
            self.devices.append(dict(udid=DEVICE, name=argv[3], state='Shutdown'))
            return SimpleNamespace(returncode=0, stdout=DEVICE + '\n', stderr='')
        if verb == 'list':
            return SimpleNamespace(returncode=0, stderr='',
                                   stdout=json.dumps({'devices': {'fixture-runtime': self.devices}}))
        if verb == 'delete':
            self.devices = [row for row in self.devices if row['udid'] != argv[3]]
        return SimpleNamespace(returncode=0, stdout='', stderr='')


class SimulatorLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = SimulatorLedger(Path(self.temp.name) / 'simulators')

    def client(self, simctl, **kwargs):
        return AppleSimulators({'BUILD_MANAGER_PROJECT_ID': 'fixture.nolf', 'BUILD_MANAGER_PROJECT': 'NOLF'},
                               runner=simctl, ledger=self.ledger, **kwargs)

    def test_record_is_written_before_create_and_removed_after_verified_delete(self):
        simctl = FakeSimctl(self.ledger)
        client = self.client(simctl)
        device = client.create(NAME, 'iPhone-17', 'iOS-27-3', purpose='evidence')
        verb, before_create = simctl.calls[0]
        self.assertEqual(verb, 'create')
        self.assertEqual(len(before_create), 1)
        self.assertEqual(before_create[0]['name'], NAME)
        self.assertIsNone(before_create[0]['udid'])
        [row] = self.ledger.records()
        self.assertEqual((row['udid'], row['project_id'], row['project'], row['purpose'], row['runtime']),
                         (DEVICE, 'fixture.nolf', 'NOLF', 'evidence', 'iOS-27-3'))
        self.assertTrue(row['created'])
        client.remove(device, NAME)
        self.assertEqual([verb for verb, _ in simctl.calls], ['create', 'list', 'delete'])
        # The record is still there while simctl deletes, and gone only afterwards.
        self.assertEqual(len(simctl.calls[-1][1]), 1)
        self.assertEqual(self.ledger.records(), [])

    def test_failed_create_drops_record_but_uncertain_create_keeps_name_owned(self):
        client = self.client(FakeSimctl(self.ledger, create='fail'))
        with self.assertRaisesRegex(RuntimeError, 'Simulator operation failed'):
            client.create(NAME, 'iPhone-17', 'iOS-27-3')
        self.assertEqual(self.ledger.records(), [])
        client = self.client(FakeSimctl(self.ledger, create='timeout'))
        with self.assertRaises(subprocess.TimeoutExpired):
            client.create(NAME, 'iPhone-17', 'iOS-27-3')
        [row] = self.ledger.records()
        self.assertEqual((row['name'], row['udid']), (NAME, None))
        # Cleanup by name, as a caller does after finding the allocated UDID, releases the pending record.
        client.remove(DEVICE, NAME)
        self.assertEqual(self.ledger.records(), [])

    def test_refused_cleanup_keeps_the_record(self):
        simctl = FakeSimctl(self.ledger)
        client = self.client(simctl)
        device = client.create(NAME, 'iPhone-17', 'iOS-27-3')
        with self.assertRaisesRegex(ValueError, 'ownership'):
            client.remove(device, 'Someone else')
        self.assertEqual([row['udid'] for row in self.ledger.records()], [DEVICE])
        self.assertNotIn('delete', [verb for verb, _ in simctl.calls])

    def test_ledger_write_failure_prevents_create(self):
        simctl = FakeSimctl(self.ledger)
        self.ledger.path.parent.mkdir(parents=True)
        self.ledger.path.write_text('not json')
        with self.assertRaises(ValueError):
            self.client(simctl).create(NAME, 'iPhone-17', 'iOS-27-3')
        self.assertEqual(simctl.calls, [])

    def test_caller_without_manager_environment_is_recorded_unattributed(self):
        with patch.dict('os.environ', {}, clear=False) as environment:
            environment.pop('BUILD_MANAGER_PROJECT_ID', None)
            environment.pop('BUILD_MANAGER_PROJECT', None)
            client = AppleSimulators(runner=FakeSimctl(self.ledger), ledger=self.ledger)
            client.create(NAME, 'iPhone-17', 'iOS-27-3')
        [row] = self.ledger.records()
        self.assertEqual((row['project_id'], row['project'], row['purpose']), (None, None, 'disposable'))

    def test_adopt_reads_the_device_name_and_release_is_idempotent(self):
        home = Path(self.temp.name) / 'home'
        folder = home / 'Library/Developer/CoreSimulator/Devices' / DEVICE
        folder.mkdir(parents=True)
        (folder / 'device.plist').write_bytes(plistlib.dumps(dict(UDID=DEVICE, name='QA iPad')))
        self.ledger.adopt(DEVICE.lower(), project_id='fixture.logistics', home=home)
        [row] = self.ledger.records()
        self.assertEqual((row['udid'], row['name'], row['purpose']), (DEVICE, 'QA iPad', 'adopted'))
        self.assertEqual(self.ledger.release(udid=DEVICE), 1)
        self.assertEqual(self.ledger.release(udid=DEVICE), 0)
        self.assertEqual(SimulatorLedger(Path(self.temp.name) / 'missing').release(udid=DEVICE), 0)
        self.assertFalse((Path(self.temp.name) / 'missing').exists())

    def test_values_must_be_short_text(self):
        for name in ('', 'line\nbreak', 'x' * 201):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.ledger.reserve(name)



class SimulatorCommandTests(unittest.TestCase):
    """build-manager simulator: adopt only unowned devices, delete only recorded ones, by exact name."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.devices = root / 'Devices'
        self.devices.mkdir()
        self.default = '11111111-0000-0000-0000-000000000001'
        (self.devices / 'device_set.plist').write_bytes(plistlib.dumps(dict(
            DefaultDevices={'runtime': {'iPhone': self.default}})))
        for udid, name in ((self.default, 'iPhone 17'), (DEVICE, 'Portal 2 Client Check')):
            (self.devices / udid).mkdir()
            (self.devices / udid / 'device.plist').write_bytes(plistlib.dumps(dict(UDID=udid, name=name)))
        for target, value in (('build_manager.simulator_ledger.ledger_directory', root / 'ledger'),
                              ('build_manager.simulator_ledger.devices_directory', self.devices)):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        from build_manager.api import ManagerAPI
        self.api = ManagerAPI(root / 'registry')
        self.owner = patch.object(type(self.api), '_simulator_owner', return_value=('io.example.portal2', 'Portal 2 iOS'))
        self.owner.start()
        self.addCleanup(self.owner.stop)

    def owners(self):
        return {row['udid']: row['owner'] for row in self.api.simulators()['simulators']}

    def test_adopt_records_only_unowned_simulators(self):
        self.assertEqual(self.owners(), {self.default: 'xcode-default', DEVICE: 'unowned'})
        with self.assertRaisesRegex(ValueError, 'xcode default'):
            self.api.adopt_simulator(self.default, project='Portal 2 iOS')
        adopted = self.api.adopt_simulator(DEVICE.lower(), project='Portal 2 iOS', purpose='client check')
        self.assertEqual((adopted['name'], adopted['project']), ('Portal 2 Client Check', 'Portal 2 iOS'))
        self.assertEqual(self.owners()[DEVICE], 'recorded')
        [record] = self.api.simulators()['records']
        self.assertEqual((record['project_id'], record['purpose']), ('io.example.portal2', 'client check'))
        with self.assertRaisesRegex(ValueError, 'already recorded'):
            self.api.adopt_simulator(DEVICE, project='Portal 2 iOS')

    def test_delete_needs_confirmation_a_record_and_the_exact_name(self):
        calls = []

        def simctl(argv, **kwargs):
            calls.append(argv[2])
            rows = [dict(udid=DEVICE, name='Portal 2 Client Check', state='Shutdown')]
            return SimpleNamespace(returncode=0, stderr='', stdout=json.dumps({'devices': {'runtime': rows}}))
        with patch('build_manager.apple_simulators._run_tool', simctl):
            with self.assertRaisesRegex(ValueError, '--confirm'):
                self.api.delete_simulator(DEVICE, name='Portal 2 Client Check')
            with self.assertRaisesRegex(ValueError, 'adopt it first'):
                self.api.delete_simulator(DEVICE, name='Portal 2 Client Check', confirmed=True)
            with self.assertRaisesRegex(ValueError, 'adopt it first'):
                self.api.delete_simulator(self.default, name='iPhone 17', confirmed=True)
            self.api.adopt_simulator(DEVICE, project='Portal 2 iOS')
            with self.assertRaisesRegex(ValueError, 'does not match'):
                self.api.delete_simulator(DEVICE, name='Something else', confirmed=True)
            self.assertEqual(calls, [])
            lent = [{'udid': DEVICE.lower(), 'state': 'active'}]
            with patch('build_manager.simulator_pool.pool_status', return_value=lent), \
                    self.assertRaisesRegex(ValueError, 'lent to a running test'):
                self.api.delete_simulator(DEVICE, name='Portal 2 Client Check', confirmed=True)
            self.assertEqual(calls, [])
            others = [{'udid': self.default, 'state': 'active'}, {'udid': DEVICE, 'state': 'idle'}]
            with patch('build_manager.simulator_pool.pool_status', return_value=others):
                result = self.api.delete_simulator(DEVICE, name='Portal 2 Client Check', confirmed=True)
        self.assertEqual(result['status'], 'deleted')
        self.assertEqual(calls, ['list', 'delete'])
        self.assertEqual(self.api.simulators()['records'], [])

    def test_create_and_adopt_require_a_named_project(self):
        original = self.owner.temp_original
        for project in (None, ''):
            with self.subTest(project=project), self.assertRaisesRegex(ValueError, '--project'):
                original(self.api, project)

    def test_cli_parses_simulator_actions(self):
        from build_manager.cli import execute, parser_for_cli
        parser = parser_for_cli()
        args = parser.parse_args(['simulator', 'delete', DEVICE, '--name', 'Portal 2 Client Check'])
        self.assertFalse(args.confirm)
        with self.assertRaisesRegex(ValueError, '--confirm'):
            execute(args, self.api)
        args = parser.parse_args(['simulator', 'adopt', DEVICE, '--project', 'Portal 2 iOS'])
        self.assertEqual(execute(args, self.api)['udid'], DEVICE)
        listed = execute(parser.parse_args(['simulator', 'list']), self.api)['simulators']
        self.assertEqual({row['udid']: row['owner'] for row in listed}, {self.default: 'xcode-default', DEVICE: 'recorded'})
        from build_manager.cli import ArgumentError
        with self.assertRaises(ArgumentError):
            parser.parse_args(['simulator', 'create', 'x', '--runtime', 'r', '--project', 'p'])


if __name__ == '__main__':
    unittest.main()
