# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A freed work-class slot goes to the best-ranked waiting job: priority, then age, then fair share."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from build_manager import scheduler, work_queue
from build_manager.profiles import save_profile

NAME = 'class:compile'
KEY = 'k' * 8
NOW = 1_000_000.0


class WorkQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.other = other.pid  # Another live job's process.

    def ticket(self, **options):
        return work_queue.Ticket(self.directory, clock=lambda: NOW, **options)

    def file(self, project, priority='normal', minutes_ago=0, pid=None):
        line = self.ticket()._line(NAME)
        line.mkdir(parents=True, exist_ok=True)
        path = line / f'{project}-{priority}-{minutes_ago}.json'
        save_profile(path, dict(project=project, priority=priority, filed=NOW - minutes_ago * 60,
                                pid=pid or self.other), allowed=work_queue.TICKET_FIELDS)
        return path

    def hold(self, slot, project):
        save_profile(self.directory / f'{KEY}.{slot}.holder.json', dict(project=project, pid=self.other),
                     allowed=work_queue.HOLDER_FIELDS)

    def test_a_higher_priority_job_goes_first_and_ties_go_to_the_first_filed(self):
        self.file('other', 'normal', minutes_ago=5)
        mine = self.ticket(project='mine', priority='high')
        self.assertEqual(mine.ahead(NAME, KEY, 1, []), 0)
        late = self.ticket(project='late')
        self.assertEqual(late.ahead(NAME, KEY, 1, []), 2)  # Behind the high one and the earlier one.
        self.assertEqual(late.ahead(NAME, KEY, 3, []), 0)  # Three free slots admit all three.

    def test_waiting_ages_a_low_priority_job_past_newer_normal_ones(self):
        self.file('patient', 'low', minutes_ago=25)  # -1, plus 2 for 25 minutes at 10 each.
        first = self.ticket(project='new')
        self.assertEqual(first.ahead(NAME, KEY, 1, []), 1)
        first.close()
        rules = dict(aging_minutes=60)
        self.assertEqual(self.ticket(project='new', rules=rules).ahead(NAME, KEY, 1, []), 0)

    def test_a_job_joins_the_line_at_its_first_wait_and_the_queue_says_why(self):
        clock = [NOW]
        waiting = work_queue.Ticket(self.directory, project='mine', clock=lambda: clock[0], label='build-device',
                                    applies=lambda name: True)
        waiting.file(NAME, '2 running, 1 allowed now')
        clock[0] += 600
        waiting.file(NAME, '1 ahead in line')
        line = list(waiting._line(NAME).glob('*.json'))
        self.assertEqual(len(line), 1)
        from build_manager.profiles import load_profile
        saved = load_profile(line[0])
        # Its age counts from the first wait, whatever held it back since.
        self.assertEqual((saved['filed'], saved['reason'], saved['label']), (NOW, '1 ahead in line', 'build-device'))
        with mock.patch.object(work_queue, 'time', mock.Mock(time=lambda: NOW + 900)):
            with mock.patch('build_manager.scheduler.CLASSES', ('compile',)):
                with mock.patch('build_manager.resources.HostResourceSlots', lambda directory: mock.Mock(directory=self.directory)):
                    rows = work_queue.waiting(self.directory)
        self.assertEqual([(row['project'], row['reason'], row['step'], row['waited_seconds']) for row in rows],
                         [('mine', '1 ahead in line', 'build-device', 900)])
        waiting.close()
        self.assertEqual(list(waiting._line(NAME).glob('*.json')), [])

    def test_a_job_only_its_own_projects_limit_holds_is_never_ahead_of_others(self):
        capped = self.ticket(project='capped', priority='high')
        capped.file(NAME, 'capped allows 1 at once', held_back=True)
        other = self.ticket(project='other')
        self.assertEqual(other.ahead(NAME, KEY, 1, []), 0)
        other.close()
        # Once its limit no longer holds it, it takes its place by rank again.
        self.assertEqual(capped.ahead(NAME, KEY, 1, []), 0)
        self.assertEqual(self.ticket(project='late').ahead(NAME, KEY, 1, []), 1)

    def test_a_project_already_holding_slots_yields_to_one_that_holds_none(self):
        self.hold(0, 'busy')
        self.file('busy', minutes_ago=5)
        fair = self.ticket(project='idle')
        self.assertEqual(fair.ahead(NAME, KEY, 1, [0]), 0)
        fair.close()
        unfair = self.ticket(project='idle', rules=dict(fair_share=False))
        self.assertEqual(unfair.ahead(NAME, KEY, 1, [0]), 1)

    def test_tickets_of_finished_jobs_are_swept_and_admission_records_the_holder(self):
        gone = subprocess.run([sys.executable, '-c', 'import os; print(os.getpid())'], capture_output=True,
                              text=True).stdout.strip()
        stale = self.file('gone', 'high', minutes_ago=50, pid=int(gone))
        mine = self.ticket(project='mine')
        self.assertEqual(mine.ahead(NAME, KEY, 1, []), 0)
        self.assertFalse(stale.exists())
        mine.admitted(NAME, KEY, [1])
        self.assertEqual(list(mine._line(NAME).glob('*.json')), [])
        holder = self.directory / f'{KEY}.1.holder.json'
        self.assertTrue(holder.exists())
        mine.close()
        self.assertFalse(holder.exists())

    def test_slot_jobs_wait_their_turn_and_say_how_many_are_ahead(self):
        self.enterContext(mock.patch.object(scheduler, 'host_state', lambda *args, **kwargs: dict(mode='normal')))
        scheduler.configure({'compile': 1}, self.directory)
        line = self.ticket()._line(NAME)
        line.mkdir(parents=True)
        save_profile(line / 'first.json', dict(project='first', priority='high', filed=NOW, pid=self.other),
                     allowed=work_queue.TICKET_FIELDS)
        notes = []
        result = scheduler.slot('compile', ['true'], wait=0, directory=self.directory, message=notes.append)
        self.assertEqual(result['status'], 'busy')
        self.assertIn('1 ahead in line', notes[0])
        (line / 'first.json').unlink()
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory,
                                        project='mine', priority='low')['status'], 'passed')
        self.assertEqual(list(line.glob('*.json')), [])
        self.assertEqual(list(self.directory.glob('*.holder.json')), [])
        with self.assertRaisesRegex(ValueError, 'low, normal or high'):
            work_queue.priority_name('urgent')
        with self.assertRaisesRegex(ValueError, 'aging_minutes'):
            scheduler.configure(directory=self.directory, queue={'aging_minutes': 0})

    def test_the_waiting_list_names_each_live_ticket(self):
        self.enterContext(mock.patch.object(scheduler, 'host_state', lambda *args, **kwargs: dict(mode='normal')))
        self.file('first', 'high', minutes_ago=3)
        rows = work_queue.waiting(self.directory)
        self.assertEqual([(row['class'], row['project'], row['priority']) for row in rows],
                         [('compile', 'first', 'high')])


if __name__ == '__main__':
    unittest.main()
