# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Idle simulators are shut down past their kind's timeout, and only when nothing holds them."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from build_manager import idle_reaper, scheduler

SHARED, RECORDED, UNOWNED, DEFAULT, KEPT = ('A' * 8, 'B' * 8, 'C' * 8, 'D' * 8, 'E' * 8)


class Host:
    """A fake simctl and ps: booted devices, process rows, and the shutdowns asked for."""

    def __init__(self):
        self.booted = {SHARED: 'Shared · iPhone 17 · iOS 26.5 · 1', RECORDED: 'Fixture Tests',
                       UNOWNED: 'Review iPad', DEFAULT: 'iPhone 17', KEPT: 'Keep me'}
        self.processes = []
        self.shutdowns = []

    def __call__(self, argv, **options):
        if argv[:4] == ['xcrun', 'simctl', 'list', 'devices']:
            rows = [dict(udid=udid, name=name, state='Booted') for udid, name in self.booted.items()]
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(devices={'iOS-26-5': rows})), '')
        if argv[0] == 'ps':
            return subprocess.CompletedProcess(argv, 0, '\n'.join(self.processes), '')
        if argv[:3] == ['xcrun', 'simctl', 'shutdown']:
            self.shutdowns.append(argv[3])
            self.booted.pop(argv[3])
            return subprocess.CompletedProcess(argv, 0, '', '')
        raise AssertionError(argv)


class IdleReaperTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = Host()
        self.leased = set()
        self.owners = {SHARED: ('shared', dict(pool='key#0')), RECORDED: ('recorded', {}),
                       DEFAULT: ('xcode-default', {}), KEPT: ('unowned', {})}
        scheduler.configure(directory=self.directory, reaper={'never': ['Keep me']})

    def lock(self, path):
        @contextmanager
        def held():
            if self.leased:
                raise RuntimeError('busy')
            yield
        return held()

    def reap(self, minutes, **options):
        return idle_reaper.reap(self.directory, now=1_000_000 + minutes * 60, run=self.host, owners=self.owners,
                                lock=self.lock, **options)

    def test_each_kind_is_shut_down_after_its_own_idle_timeout_and_logged_with_its_reason(self):
        self.assertEqual(self.reap(0)['shutdown'], [])  # Starts every idle clock.
        self.assertEqual([row['udid'] for row in self.reap(11)['shutdown']], [SHARED])
        self.assertEqual([row['udid'] for row in self.reap(31)['shutdown']], [RECORDED])
        result = self.reap(61)
        self.assertEqual(sorted(row['udid'] for row in result['shutdown']), [UNOWNED, DEFAULT])
        self.assertEqual(self.host.shutdowns, [SHARED, RECORDED, UNOWNED, DEFAULT])
        self.assertEqual(result['kept'], [dict(udid=KEPT, name='Keep me', owner='unowned',
                                               reason='on the never-reap list')])
        log = [json.loads(line) for line in (self.directory / idle_reaper.LOG).read_text().splitlines()]
        self.assertEqual(len(log), 4)
        self.assertIn('nothing used it for 11 min (the shared limit is 10 min)', log[0]['reason'])

    def test_a_lease_a_client_or_an_open_simulator_app_holds_a_device_and_restarts_its_clock(self):
        self.reap(0)
        self.leased.add(SHARED)
        self.host.processes = [
            f'01:02:03 /usr/bin/xcodebuild test -destination id={RECORDED}',
            f'2-00:00:00 /usr/bin/simctl spawn {DEFAULT} notifyutil -w com.apple.x',  # Forgotten: ignored.
            f'05:00 /Applications/Xcode.app/Contents/Developer/Applications/Simulator.app/Contents/MacOS/Simulator',
            f'09:00 launchd_sim /Users/x/Library/Developer/CoreSimulator/Devices/{UNOWNED}/data/var/run/launchd',
        ]
        result = self.reap(120)
        self.assertEqual(result['shutdown'], [])
        reasons = {row['udid']: row['reason'] for row in result['kept']}
        self.assertEqual(reasons[SHARED], 'leased')
        self.assertTrue(reasons[RECORDED].startswith('xcodebuild is using it'))
        self.assertEqual(reasons[UNOWNED], 'Simulator.app is open')
        self.assertEqual(reasons[DEFAULT], 'Simulator.app is open')
        # Released and closed: each clock starts again rather than reaping at once.
        self.leased.clear()
        self.host.processes = []
        self.assertEqual(self.reap(121)['shutdown'], [])
        self.assertEqual([row['udid'] for row in self.reap(132)['shutdown']], [SHARED])

    def test_dry_run_reports_and_shuts_nothing_down(self):
        scheduler.configure(directory=self.directory, reaper={'dry_run': True})
        self.reap(0)
        result = self.reap(90)
        self.assertTrue(result['dry_run'])
        self.assertEqual(len(result['shutdown']), 4)
        self.assertEqual(self.host.shutdowns, [])
        self.assertFalse((self.directory / idle_reaper.LOG).exists())
        self.assertEqual(len(self.reap(91, dry_run=False)['shutdown']), 4)

    def test_looking_only_reports_without_shutting_down_or_starting_idle_clocks(self):
        self.reap(0)
        state = (self.directory / idle_reaper.STATE).read_text()
        looked = self.reap(90, look_only=True)
        self.assertEqual(len(looked['shutdown']), 4)
        self.assertEqual(self.host.shutdowns, [])
        self.assertEqual((self.directory / idle_reaper.STATE).read_text(), state)

    def test_settings_are_checked_and_ps_elapsed_times_parse(self):
        with self.assertRaisesRegex(ValueError, 'idle minutes'):
            scheduler.configure(directory=self.directory, reaper={'shared_minutes': 0})
        with self.assertRaisesRegex(ValueError, 'Reaper settings are'):
            scheduler.configure(directory=self.directory, reaper={'sometimes': True})
        self.assertEqual(scheduler.machine_settings(self.directory)['reaper']['unowned_minutes'], 60)
        self.assertEqual([idle_reaper._seconds(text) for text in ('05', '01:05', '02:01:05', '3-02:01:05')],
                         [5, 65, 7265, 266465])

    def test_automatic_passes_are_off_under_the_test_runner(self):
        self.assertTrue(idle_reaper.disabled())
        self.assertIsNone(idle_reaper.maybe_reap(self.directory))


if __name__ == '__main__':
    unittest.main()
