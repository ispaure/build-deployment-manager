# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A copy runs on for as long as data reaches the device, and is stopped once it no longer does."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock

from build_manager import install_progress as progress
from build_manager.apple_devices import device_json


class CopyWatchTests(unittest.TestCase):
    def setUp(self):
        self.now, self.bytes, self.interface, self.reports = 0.0, 5_000, 'utun7', []
        self.app = Path(self.enterContext(TemporaryDirectory()))
        self.watch = progress.CopyWatch('device', self.app, report=self.reports.append, clock=lambda: self.now,
                                        interface=lambda device: self.interface,
                                        sent=lambda interface: self.bytes if interface == self.interface else None)

    def run_for(self, seconds, rate):
        """Seconds until the copy was stopped, or None when it was still running at the end."""
        began = self.now
        while self.now - began < seconds:
            self.now += 1
            self.bytes += rate
            try:
                self.watch()
            except progress.Stalled as error:
                self.error = str(error)
                return self.now - began
        return None

    def test_a_slow_copy_runs_for_hours_and_a_stuck_one_stops(self):
        self.assertIsNone(self.run_for(3 * 3600, 300_000))
        self.assertAlmostEqual(self.reports[-1], 3 * 3600 * 300_000, delta=5_000_000)
        self.assertAlmostEqual(self.run_for(3600, 0), progress.STALL_SECONDS, delta=10)
        self.assertIn('after 3.2 GB', self.error)

    def test_a_pause_shorter_than_the_limit_does_not_stop_it(self):
        for _ in range(4):
            self.assertIsNone(self.run_for(120, 1_000_000))
            self.assertIsNone(self.run_for(progress.STALL_SECONDS - 60, 0))

    def test_the_managers_own_small_queries_do_not_count_as_progress(self):
        self.assertIsNone(self.run_for(120, 1_000_000))
        self.assertIsNotNone(self.run_for(3600, 2_000))

    def test_a_copy_that_moves_to_another_interface_is_still_followed(self):
        self.assertIsNone(self.run_for(120, 1_000_000))
        self.interface, self.bytes = 'utun9', 0
        self.assertIsNone(self.run_for(3600, 1_000_000))

    def test_an_interface_found_late_starts_the_wait_afresh(self):
        self.interface = ''
        with mock.patch.object(progress, 'tree_size', return_value=12_000_000_000):
            self.assertIsNone(self.run_for(900, 0))
        self.interface = 'utun7'
        self.assertIsNone(self.run_for(progress.STALL_SECONDS - 60, 0))

    def test_without_a_counter_the_limit_grows_with_the_app(self):
        self.interface = ''
        with mock.patch.object(progress, 'tree_size', return_value=3_600_000_000):
            self.assertAlmostEqual(self.run_for(7200, 0), 3600, delta=10)
        self.assertIn('could not be read', self.error)
        self.assertEqual(progress.size_limit(50_000_000), progress.STALL_SECONDS)

    def test_the_counter_is_read_from_the_interfaces_link_row(self):
        listing = ('Name       Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll\n'
                   'utun12     1380  <Link#30>                          300     0     118552      210     0      22477     0\n'
                   'utun12     1380  fd3b:14ce:a fd3b:14ce:aa32::2      300     -     118552      210     -      22477     -\n')
        with mock.patch.object(progress, '_output', return_value=listing):
            self.assertEqual(progress.sent_through('utun12'), 22477)
        with mock.patch.object(progress, '_output', return_value=''):
            self.assertIsNone(progress.sent_through('utun12'))

    def test_the_interface_comes_from_the_devices_own_tunnel_address(self):
        row = dict(connectionProperties=dict(tunnelIPAddress='fd3b:14ce:aa32::1'))
        with mock.patch('build_manager.apple_devices.device_json', return_value=dict(devices=[row])), \
                mock.patch('build_manager.device_install.ios_match', return_value=row), \
                mock.patch.object(progress, '_output', return_value='  interface: utun12\n      flags: <UP>\n') as asked:
            self.assertEqual(progress.tunnel_interface('device'), 'utun12')
            self.assertEqual(asked.call_args.args[-1], 'fd3b:14ce:aa32::1')
            row['connectionProperties']['tunnelIPAddress'] = None
            self.assertEqual(progress.tunnel_interface('device'), '')


@unittest.skipIf(os.name == 'nt', 'devicectl runs on macOS')
class WatchedCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, PATH=f'{self.temp}:{os.environ["PATH"]}'))

    def tool(self, body):
        path = self.temp / 'xcrun'
        path.write_text(f'#!{sys.executable}\nimport json,os,pathlib,sys,time\n'
                        f'pathlib.Path({str(self.temp / "pid")!r}).write_text(str(os.getpid()))\n{body}\n')
        path.chmod(0o755)

    def test_a_watched_command_returns_its_result_and_keeps_its_errors(self):
        self.tool('time.sleep(1.5);pathlib.Path(sys.argv[-1]).write_text('
                  'json.dumps(dict(info=dict(outcome="success"),result=dict(done=True))))')
        calls = []
        self.assertEqual(device_json(['device'], timeout=30, watch=lambda: calls.append(1)), dict(done=True))
        self.assertTrue(calls)
        import subprocess
        self.tool('sys.exit("ERROR: refused")')
        with self.assertRaises(subprocess.CalledProcessError) as raised, mock.patch('sys.stderr'):
            device_json(['device'], timeout=30, watch=lambda: None)
        self.assertIn('ERROR: refused', raised.exception.stderr)

    def test_a_stalled_command_is_stopped(self):
        self.tool('time.sleep(60)')

        def watch():
            raise progress.Stalled('stuck')
        began = time.monotonic()
        with self.assertRaises(progress.Stalled):
            device_json(['device'], timeout=50, watch=watch)
        self.assertLess(time.monotonic() - began, 30)
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.temp / 'pid').read_text()), 0)


if __name__ == '__main__':
    unittest.main()
