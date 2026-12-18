# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from build_manager.apple_simulators import AppleSimulators
from build_manager.simulator_ledger import SimulatorLedger
from build_manager.simulator_pool import (SHARED_PROJECT, SHARED_PROJECT_ID, Lease, SimulatorPool, installed_apps,
                                          pool_name, pool_status, resolve_profile)

IOS_27 = 'com.apple.CoreSimulator.SimRuntime.iOS-27-3'
IOS_26 = 'com.apple.CoreSimulator.SimRuntime.iOS-26-5'
PHONE = 'com.apple.CoreSimulator.SimDeviceType.iPhone-17'
PRO = 'com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro'
PAD = 'com.apple.CoreSimulator.SimDeviceType.iPad-A16'
DUO = 'com.apple.CoreSimulator.SimDeviceType.iPhone-Duo'
SUPPORTED = [dict(identifier=PRO, productFamily='iPhone'), dict(identifier=PHONE, productFamily='iPhone'),
             dict(identifier=PAD, productFamily='iPad')]
RUNTIMES = dict(runtimes=[
    dict(identifier=IOS_26, version='26.5', platform='iOS', isAvailable=True, supportedDeviceTypes=SUPPORTED),
    dict(identifier=IOS_27, version='27.3', platform='iOS', isAvailable=True,
         supportedDeviceTypes=[*SUPPORTED, dict(identifier=DUO, productFamily='iPhone')]),
    dict(identifier='com.apple.CoreSimulator.SimRuntime.tvOS-27-3', version='27.3', platform='tvOS',
         isAvailable=True, supportedDeviceTypes=[])])
DEVICE_TYPES = dict(devicetypes=[dict(identifier=DUO, productFamily='iPhone'), dict(identifier=PRO, productFamily='iPhone'),
                                 dict(identifier=PHONE, productFamily='iPhone'), dict(identifier=PAD, productFamily='iPad')])


class FakeSimctl:
    """A simctl that keeps devices in memory and app containers on disk, like CoreSimulator."""

    def __init__(self, devices_root):
        self.devices_root = Path(devices_root)
        self.devices = {}
        self.calls = []
        self.fail = set()

    def install(self, udid, bundle):
        container = self.devices_root / udid / 'data/Containers/Bundle/Application' / uuid4().hex
        container.mkdir(parents=True)
        (container / '.com.apple.mobile_container_manager.metadata.plist').write_bytes(
            plistlib.dumps(dict(MCMMetadataIdentifier=bundle)))

    def __call__(self, argv, **_options):
        arguments = argv[2:]
        self.calls.append(arguments)
        action = arguments[0]
        output = ''
        if action in self.fail:
            return subprocess.CompletedProcess(argv, 1, '', f'{action} failed')
        if arguments[:2] == ['list', 'devices']:
            output = json.dumps(dict(devices={IOS_27: [dict(udid=udid, **row) for udid, row in self.devices.items()]}))
        elif arguments[:2] == ['list', 'runtimes']:
            output = json.dumps(RUNTIMES)
        elif arguments[:2] == ['list', 'devicetypes']:
            output = json.dumps(DEVICE_TYPES)
        elif action == 'create':
            output = str(uuid4()).upper()
            self.devices[output] = dict(name=arguments[1], state='Shutdown')
            (self.devices_root / output).mkdir(parents=True)
        elif action == 'boot':
            assert self.devices[arguments[1]]['state'] == 'Shutdown', 'boot needs a shut-down device'
            self.devices[arguments[1]]['state'] = 'Booted'
        elif action == 'shutdown':
            self.devices[arguments[1]]['state'] = 'Shutdown'
        elif action == 'erase':
            assert self.devices[arguments[1]]['state'] == 'Shutdown', 'erase needs a shut-down device'
            for metadata in (self.devices_root / arguments[1]).glob('data/Containers/Bundle/Application/*/.com*'):
                metadata.unlink()
        elif action == 'uninstall':
            assert self.devices[arguments[1]]['state'] == 'Booted', 'uninstall needs a booted device'
            for metadata in (self.devices_root / arguments[1]).glob('data/Containers/Bundle/Application/*/.com*'):
                if plistlib.loads(metadata.read_bytes())['MCMMetadataIdentifier'] == arguments[2]:
                    metadata.unlink()
        elif action == 'delete':
            del self.devices[arguments[1]]
        return subprocess.CompletedProcess(argv, 0, output, '')

    def count(self, action):
        return sum(1 for call in self.calls if call[0] == action)


class SimulatorPoolTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.simctl = FakeSimctl(self.root / 'Devices')
        self.ledger = SimulatorLedger(self.root / 'ledger')
        self.waited = []

    def client(self, project='Portal 2 iOS'):
        return AppleSimulators(runner=self.simctl, project_id='p.' + project, project=project, ledger=self.ledger)

    def pool(self, client=None, capacity=2):
        clock = iter(range(0, 10_000, 100))
        return SimulatorPool(client or self.client(), directory=self.root / 'pool', devices_root=self.root / 'Devices',
                             capacity=capacity, sleep=lambda _seconds: None, clock=lambda: next(clock))

    def test_profiles_default_to_the_newest_runtime_and_plain_model(self):
        self.assertEqual(resolve_profile(RUNTIMES, DEVICE_TYPES), (PHONE, IOS_27))
        self.assertEqual(resolve_profile(RUNTIMES, DEVICE_TYPES, family='ipad'), (PAD, IOS_27))
        self.assertEqual(resolve_profile(RUNTIMES, DEVICE_TYPES, family='duo'), (DUO, IOS_27))
        self.assertEqual(resolve_profile(RUNTIMES, DEVICE_TYPES, runtime=IOS_26), (PHONE, IOS_26))
        self.assertEqual(resolve_profile(RUNTIMES, DEVICE_TYPES, device_type=DUO), (DUO, IOS_27))
        with self.assertRaisesRegex(ValueError, 'no duo simulator model'):
            resolve_profile(RUNTIMES, DEVICE_TYPES, runtime=IOS_26, family='duo')
        with self.assertRaisesRegex(ValueError, 'not installed'):
            resolve_profile(RUNTIMES, DEVICE_TYPES, runtime='com.apple.CoreSimulator.SimRuntime.iOS-9-0')
        with self.assertRaisesRegex(ValueError, 'family'):
            resolve_profile(RUNTIMES, DEVICE_TYPES, family='watch')
        self.assertEqual(pool_name(PHONE, IOS_27, 0), 'Shared · iPhone 17 · iOS 27.3 · 1')

    def test_projects_share_one_simulator_that_is_reset_between_leases(self):
        with self.pool().lease() as first:
            self.assertEqual(self.simctl.devices[first.udid]['state'], 'Booted')
            self.assertEqual((first.device_type, first.runtime, first.slot, first.erased), (PHONE, IOS_27, 0, False))
            self.simctl.install(first.udid, 'io.github.ispaure.portal2-ios')
            self.assertEqual(pool_status(self.root / 'pool')[0]['state'], 'active')
            self.assertEqual(pool_status(self.root / 'pool')[0]['project'], 'Portal 2 iOS')
        folder = self.root / 'Devices' / first.udid
        self.assertEqual(installed_apps(folder), frozenset())
        self.assertEqual(self.simctl.devices[first.udid]['state'], 'Shutdown')
        self.assertIn(['keychain', first.udid, 'reset'], self.simctl.calls)
        self.assertEqual(pool_status(self.root / 'pool'), [])
        with self.pool(self.client('FlatOut 2 iOS')).lease(PHONE, IOS_27) as second:
            self.assertEqual(second.udid, first.udid)
        self.assertEqual(self.simctl.count('create'), 1)
        self.assertEqual(self.simctl.count('erase'), 0)
        record, = self.ledger.records()
        self.assertEqual((record['project_id'], record['project'], record['name'], record['udid']),
                         (SHARED_PROJECT_ID, SHARED_PROJECT, 'Shared · iPhone 17 · iOS 27.3 · 1', first.udid))
        self.assertEqual(record['pool'], f'{PHONE} {IOS_27}#0')

    def test_concurrent_leases_use_separate_slots_up_to_capacity(self):
        with self.pool().lease() as first, self.pool().lease() as second:
            self.assertEqual((first.slot, second.slot), (0, 1))
            self.assertNotEqual(first.udid, second.udid)
            with self.assertRaisesRegex(TimeoutError, 'All 2 shared simulators'):
                with self.pool().lease(timeout=300, wait=self.waited.append):
                    pass
        self.assertEqual(self.waited, ['Waiting for one of 2 shared simulators…'])
        self.assertEqual(self.simctl.count('create'), 2)
        with self.pool().lease(family='ipad') as tablet:
            self.assertEqual((tablet.device_type, tablet.slot), (PAD, 0))

    def test_a_failed_test_still_resets_and_an_interrupted_lease_is_erased_next_time(self):
        with self.assertRaisesRegex(RuntimeError, 'test failed'):
            with self.pool().lease() as lease:
                self.simctl.install(lease.udid, 'app')
                raise RuntimeError('test failed')
        self.assertEqual(installed_apps(self.root / 'Devices' / lease.udid), frozenset())
        self.assertEqual(self.simctl.devices[lease.udid]['state'], 'Shutdown')
        # A run killed mid-lease leaves its lease file and a booted device.
        with self.pool().lease() as lease:
            pass
        state = next((self.root / 'pool').glob('*.0.lock')).with_suffix('.json')
        state.write_text(json.dumps(dict(schema=1, values=dict(udid=lease.udid, project='Killed'))))
        self.simctl.devices[lease.udid]['state'] = 'Booted'
        self.assertEqual(pool_status(self.root / 'pool')[0]['state'], 'interrupted')
        with self.pool().lease() as again:
            self.assertTrue(again.erased)
            self.assertEqual(again.udid, lease.udid)
        self.assertEqual(self.simctl.count('erase'), 1)
        self.assertFalse(state.exists())

    def test_a_reset_that_fails_keeps_the_marker_so_the_next_lease_erases(self):
        self.simctl.fail.add('keychain')
        with self.assertRaisesRegex(RuntimeError, 'keychain failed'):
            with self.pool().lease():
                pass
        self.assertEqual(pool_status(self.root / 'pool')[0]['state'], 'interrupted')
        self.simctl.fail.clear()
        with self.pool().lease(fresh=False) as lease:
            self.assertTrue(lease.erased)

    def test_fresh_leases_erase_and_deleted_devices_are_recreated(self):
        with self.pool().lease() as first:
            pass
        erased = self.simctl.count('erase')
        with self.pool().lease(fresh=True) as lease:
            self.assertTrue(lease.erased)
        # Before and after: settings it changed never reach the next borrower.
        self.assertEqual(self.simctl.count('erase') - erased, 2)
        self.assertEqual(self.simctl.devices[lease.udid]['state'], 'Shutdown')
        self.assertEqual(first.udid, lease.udid)
        del self.simctl.devices[lease.udid]  # deleted in Xcode
        with self.pool().lease() as again:
            self.assertNotEqual(again.udid, lease.udid)
        record, = self.ledger.records()
        self.assertEqual(record['udid'], again.udid)

    def test_cli_runs_the_command_on_the_lease_and_returns_its_exit_code(self):
        from contextlib import contextmanager
        from build_manager import cli
        lease = Lease('AAAAAAAA-0000-4000-8000-000000000000', 'Shared · iPhone 17 · iOS 27.3 · 1', PHONE, IOS_27, 0)
        seen = []

        @contextmanager
        def lend(_self, device_type=None, runtime=None, **options):
            seen.append((device_type, runtime, options['family'], options['fresh']))
            yield lease
        check = ('import os, sys; sys.exit(0 if os.environ["BUILD_MANAGER_SIMULATOR_UDID"] == sys.argv[1] '
                 '== sys.argv[2][4:] else 5)')
        with patch.object(AppleSimulators, 'lease', lend), patch.object(cli, 'emit', lambda value: seen.append(value)):
            code = cli.main(['--registry', str(self.root / 'registry.json'), 'simulator', 'lease', '--family', 'ipad',
                             '--fresh', '--', sys.executable, '-c', check, lease.udid, 'udid{udid}'])
            failed = cli.main(['--registry', str(self.root / 'registry.json'), 'simulator', 'lease', '--',
                               sys.executable, '-c', 'raise SystemExit(4)'])
        self.assertEqual((code, failed), (0, 4))
        self.assertEqual(seen[0], (None, None, 'ipad', True))
        self.assertEqual((seen[1]['udid'], seen[1]['status'], seen[1]['ok']), (lease.udid, 'passed', True))
        self.assertEqual((seen[3]['exit_code'], seen[3]['ok']), (4, False))


    def test_a_held_lease_prints_the_device_and_lasts_until_stdin_closes(self):
        from contextlib import contextmanager
        import io
        import json
        from build_manager import cli
        lease = Lease('AAAAAAAA-0000-4000-8000-000000000000', 'Shared · iPad A16 · iOS 27.3 · 1', PHONE, IOS_27, 0)
        events = []

        class Borrower(io.StringIO):
            def __iter__(self):
                events.append('waiting')    # the device line is out before the Manager waits
                return super().__iter__()

        @contextmanager
        def lend(_self, device_type=None, runtime=None, **options):
            events.append('lent')
            yield lease
            events.append('released')
        printed = io.StringIO()
        with patch.object(AppleSimulators, 'lease', lend), patch.object(cli, 'emit', events.append), \
                patch.object(sys, 'stdin', Borrower('anything\n')), patch.object(sys, 'stdout', printed):
            code = cli.main(['--registry', str(self.root / 'registry.json'), 'simulator', 'lease', '--hold',
                             '--family', 'ipad'])
            refused = cli.main(['--registry', str(self.root / 'registry.json'), 'simulator', 'lease', '--hold',
                                '--', 'true'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(printed.getvalue().splitlines()[0])['udid'], lease.udid)
        self.assertEqual(events[:3], ['lent', 'waiting', 'released'])
        self.assertEqual(events[3]['status'], 'passed')
        self.assertNotEqual(refused, 0)

if __name__ == '__main__':
    unittest.main()
