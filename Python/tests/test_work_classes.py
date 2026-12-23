# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Host-wide work-class slots: capacities, queueing, a killed holder freeing its slot, and the slot command."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import scheduler

HOLD = ('import sys;sys.path[:0]={path!r};from build_manager import scheduler;'
        'scheduler.slot({name!r},hold=True,directory={directory!r})')


class WorkClassTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.directory = self.temp / 'resources'
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(scheduler.SLOT_ENVIRONMENT, None)

    def holder(self, name='compile'):
        """Another process holding one slot of ``name``; closing its stdin releases it."""
        process = subprocess.Popen([sys.executable, '-c', HOLD.format(path=sys.path, name=name,
                                                                      directory=str(self.directory))],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.kill)
        self.assertEqual(json.loads(process.stdout.readline())['work_class'], name)
        return process

    def test_capacities_default_from_the_core_count_and_saved_ones_override_some(self):
        self.assertEqual(scheduler.default_capacities(8)['compile'], 1)
        self.assertEqual(scheduler.default_capacities(24)['compile'], 2)
        settings = scheduler.configure({'compile': 3}, self.directory)
        self.assertEqual(settings['capacities']['compile'], 3)
        self.assertEqual(settings['capacities']['device'], 1)
        for wrong in ({'compile': 0}, {'gpu': 1}, {'io': 1.5}):
            with self.assertRaisesRegex(ValueError, 'capacities'):
                scheduler.configure(wrong, self.directory)
        with self.assertRaisesRegex(ValueError, 'Unknown work class'):
            scheduler.resource('gpu')

    def test_a_full_class_queues_and_a_killed_holder_frees_its_slot(self):
        scheduler.configure({'compile': 1, 'io': 2}, self.directory)
        marker = self.temp / 'ran'
        run = [sys.executable, '-c', f'import os,pathlib;pathlib.Path({str(marker)!r}).write_text('
                                     f'os.environ[{scheduler.SLOT_ENVIRONMENT!r}])']
        holder = self.holder()
        notes = []
        busy = scheduler.slot('compile', run, wait=0.3, directory=self.directory, message=notes.append)
        self.assertEqual(busy['status'], 'busy')
        self.assertFalse(marker.exists())
        self.assertIn('all 1 are in use', notes[0])
        # Another class, or a class with room, is not held up.
        self.assertEqual(scheduler.slot('io', ['true'], wait=0, directory=self.directory)['status'], 'passed')
        holder.kill()
        holder.wait()
        result = scheduler.slot('compile', ['--', *run], wait=5, directory=self.directory)
        self.assertEqual((result['status'], result['exit_code']), ('passed', 0))
        self.assertEqual(marker.read_text(), 'compile')
        self.assertEqual(scheduler.slot('compile', ['false'], wait=5, directory=self.directory)['exit_code'], 1)

    def test_a_raised_capacity_admits_more_and_a_job_in_a_slot_reuses_it(self):
        scheduler.configure({'compile': 1}, self.directory)
        self.holder()
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'busy')
        scheduler.configure({'compile': 2}, self.directory)
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'passed')
        scheduler.configure({'compile': 1}, self.directory)
        with mock.patch.dict(os.environ, {scheduler.SLOT_ENVIRONMENT: 'compile'}):
            self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'],
                             'passed')

    def test_the_command_needs_a_command_or_hold_and_exits_75_when_no_slot_freed(self):
        with self.assertRaisesRegex(ValueError, 'Name the command'):
            scheduler.slot('io', [], directory=self.directory)
        with self.assertRaisesRegex(ValueError, 'not both'):
            scheduler.slot('io', ['true'], hold=True, directory=self.directory)
        from build_manager.cli import main
        scheduler.configure({'device': 1}, self.directory)
        self.holder('device')
        stream = StringIO()
        original = scheduler.HostResourceSlots.__init__

        def here(slots, directory=None):
            original(slots, self.directory)
        with redirect_stdout(stream), mock.patch.object(scheduler.HostResourceSlots, '__init__', here):
            code = main(['--registry', str(self.temp / 'registry'), 'slot', '--class', 'device',
                         '--wait', '0', '--', 'true'])
        self.assertEqual(code, 75)
        self.assertEqual(json.loads(stream.getvalue().splitlines()[-1])['status'], 'busy')


if __name__ == '__main__':
    unittest.main()
