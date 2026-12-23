# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Steps record the host load they ran under; a timeout under overload is starved and retried once."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import Executor, Phase, Plan, host_load


class HostLoadTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(host_load, 'cores', return_value=4))

    def test_the_tracker_samples_at_most_every_interval_and_judges_starvation_per_core(self):
        now, values = [0.0], iter([2.0, 30.0, 40.0, 10.0])
        tracker = host_load.LoadTracker(sample=lambda: next(values), clock=lambda: now[0])
        tracker.poll()  # Too soon: not sampled.
        now[0] = 6
        tracker.poll()
        now[0] = 12
        tracker.poll()
        record = tracker.record()
        self.assertEqual(record, dict(cores=4, start=2.0, peak=40.0, mean=20.5, samples=4))
        self.assertTrue(host_load.starved(record))
        self.assertFalse(host_load.starved(dict(record, mean=5.0)))
        self.assertEqual(host_load.LoadTracker(sample=lambda: None).record(), {})
        self.assertIn('5.1 per core', host_load.describe(record))

    def test_the_wait_for_calm_returns_when_the_load_falls_or_runs_out(self):
        loads, clock = iter([20.0, 20.0, 2.0]), [0.0]
        notes = []
        self.assertTrue(host_load.wait_for_calm(lambda: False, notes.append, sample=lambda: next(loads),
                                                sleep=lambda seconds: None, clock=lambda: clock[0]))
        self.assertEqual(len(notes), 1)
        def tick(seconds):
            clock[0] += seconds
        self.assertFalse(host_load.wait_for_calm(lambda: False, sample=lambda: 20.0, sleep=tick,
                                                 clock=lambda: clock[0], limit=60))
        self.assertFalse(host_load.wait_for_calm(lambda: True, sample=lambda: 20.0, sleep=tick))

    def run_plan(self, effect, marker):
        # The first attempt hangs past its timeout; the retry finds the marker and passes.
        code = (f'from pathlib import Path;import time;m=Path({str(marker)!r})\n'
                'if m.exists(): print("second attempt")\n'
                'else:\n m.touch();print("first attempt",flush=True);time.sleep(30)')
        phase = Phase('build', (sys.executable, '-c', code), str(self.temp), effect=effect, timeout=1, stop_grace=1)
        plan = Plan('Fixture', 'Build', {}, (phase,), str(self.temp / 'workspace'))
        return Executor().run(plan, self.temp / ('run-' + effect), confirmed=True)

    def test_a_starved_timeout_is_retried_once_after_the_load_falls(self):
        with mock.patch.object(host_load, 'load', return_value=40.0), \
                mock.patch.object(host_load, 'wait_for_calm', return_value=True) as calm:
            report = self.run_plan('build', self.temp / 'build-marker')
        row = report['phases'][0]
        self.assertEqual(row['status'], 'passed', row)
        calm.assert_called_once()
        self.assertEqual(row['starved_retry']['log'], 'build.starved.log')
        self.assertEqual(row['starved_retry']['host_load']['cores'], 4)
        self.assertIn('first attempt', (self.temp / 'run-build/build.starved.log').read_text())
        self.assertIn('second attempt', (self.temp / 'run-build/build.log').read_text())

    def test_a_starved_timeout_that_stays_busy_or_cannot_repeat_is_reported_not_retried(self):
        with mock.patch.object(host_load, 'load', return_value=40.0), \
                mock.patch.object(host_load, 'wait_for_calm', return_value=False):
            row = self.run_plan('build', self.temp / 'busy-marker')['phases'][0]
        self.assertEqual(row['status'], 'timeout')
        self.assertTrue(row['starved'])
        self.assertIn('most likely starved of CPU, not stuck', row['error'])
        self.assertIn('not retried', row['error'])
        with mock.patch.object(host_load, 'load', return_value=40.0), \
                mock.patch.object(host_load, 'wait_for_calm') as calm:
            row = self.run_plan('maintain', self.temp / 'maintain-marker')['phases'][0]
        self.assertEqual(row['status'], 'timeout')
        calm.assert_not_called()
        # A timeout on a quiet host is an ordinary timeout.
        with mock.patch.object(host_load, 'load', return_value=1.0):
            row = self.run_plan('test', self.temp / 'quiet-marker')['phases'][0]
        self.assertEqual(row['status'], 'timeout')
        self.assertNotIn('starved', row)
        self.assertEqual(row['host_load']['mean'], 1.0)


if __name__ == '__main__':
    unittest.main()
