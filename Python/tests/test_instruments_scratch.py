# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Only idle instruments*.ktrace scratch goes, and nothing while a recording runs."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from build_manager.instruments_scratch import leftovers, remove, sweep


class InstrumentsScratchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix='instruments-scratch-contract-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.now = time.time() + 3600  # every file written below is an hour idle

    def file(self, name, data=b'k' * 8192):
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_only_idle_kernel_traces_with_the_recorder_name_are_found(self):
        idle = self.file('instrumentsAb12Cd.ktrace')
        self.file('instruments.ktrace')                  # not the recorder's random name
        self.file('instrumentsAb12Cd.ktrace.keep')       # different suffix
        self.file('recording.trace')                     # a saved document, never scratch
        (self.root / 'instrumentsZz99Yy.ktrace').mkdir()  # not a regular file
        os.symlink(idle, self.root / 'instrumentsLn00Kk.ktrace')
        rows = leftovers(temp_root=self.root, now=self.now, is_recording=lambda: False)
        self.assertEqual([row['path'] for row in rows], [str(idle)])
        self.assertGreater(rows[0]['allocated_bytes'], 0)

    def test_a_recently_written_trace_is_kept(self):
        self.file('instrumentsAb12Cd.ktrace')
        self.assertEqual(leftovers(temp_root=self.root, now=time.time(), is_recording=lambda: False), [])

    def test_nothing_is_found_or_removed_while_a_recording_runs(self):
        trace = self.file('instrumentsAb12Cd.ktrace')
        self.assertEqual(leftovers(temp_root=self.root, now=self.now, is_recording=lambda: True), [])
        rows = leftovers(temp_root=self.root, now=self.now, is_recording=lambda: False)
        outcome = remove(rows, now=self.now, is_recording=lambda: True)
        self.assertEqual(outcome['removed'], [])
        self.assertIn('A recording is running.', outcome['skipped'][0])
        self.assertTrue(trace.exists())

    def test_sweep_removes_idle_traces_and_counts_the_space(self):
        trace = self.file('instrumentsAb12Cd.ktrace')
        other = self.file('notes.txt')
        outcome = sweep(temp_root=self.root, now=self.now, is_recording=lambda: False)
        self.assertEqual(outcome['removed'], [str(trace)])
        self.assertGreater(outcome['regained'], 0)
        self.assertFalse(trace.exists())
        self.assertTrue(other.exists())

    def test_a_trace_replaced_after_review_is_rechecked(self):
        trace = self.file('instrumentsAb12Cd.ktrace')
        rows = leftovers(temp_root=self.root, now=self.now, is_recording=lambda: False)
        trace.unlink()
        outcome = remove(rows, now=self.now, is_recording=lambda: False)
        self.assertEqual(outcome['removed'], [])
        self.assertTrue(outcome['skipped'])

    def test_a_missing_temp_folder_finds_nothing(self):
        self.assertEqual(leftovers(temp_root=self.root / 'absent', is_recording=lambda: False), [])


if __name__ == '__main__':
    unittest.main()
