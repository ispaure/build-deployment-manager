# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The project list says what a run is doing: its step, its place in the host line, or why it failed."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import history, work_queue
from build_manager.run_activity import compact, describe, minutes, ordinal

NOW = datetime(2026, 12, 24, 4, tzinfo=timezone.utc)


def ago(**delta):
    return (NOW - timedelta(**delta)).isoformat()


def queue(*tickets, mode='normal', allowed=2):
    return dict(mode=mode, capacities=dict(compile=2, device=2), allowed=dict(compile=allowed, device=2),
                tickets=list(tickets))


def ticket(step, position, waited=360, project='Game', work_class='compile', reason='2 running, 2 allowed now'):
    return {'class': work_class, 'project': project, 'step': step, 'position': position,
            'waited_seconds': waited, 'reason': reason, 'priority': 'normal', 'pid': 1}


def running(*steps):
    return dict(status='running', project='Game', started_at=ago(minutes=20), steps=list(steps))


BUILD = dict(id='build-device', label='Build', status='running', started_at=ago(minutes=3, seconds=10))
INSTALL = dict(id='install-ios-device-1-iPhone-Duo', label='Install on iPhone Duo', status='running',
               started_at=ago(minutes=1, seconds=5))


class DescribeTests(unittest.TestCase):
    def test_words(self):
        self.assertEqual([minutes(s) for s in (5, 60, 359, 3900)], ['<1 min', '1 min', '5 min', '1 h 5 min'])
        self.assertEqual([ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 103)],
                         ['1st', '2nd', '3rd', '4th', '11th', '12th', '13th', '21st', '22nd', '103rd'])
        self.assertEqual(compact('x' * 60), 'x' * 55 + '…')

    def test_a_running_step_shows_its_label_and_time(self):
        text, detail = describe(running(BUILD), queue(), NOW)
        self.assertEqual(text, 'Build · 3 min')
        self.assertIn('build-device', detail)
        self.assertEqual(describe(running(INSTALL), queue(), NOW)[0], 'Install on iPhone Duo · 1 min')
        self.assertEqual(describe(running(BUILD, INSTALL), queue(), NOW)[0], 'Build +1 · 3 min')

    def test_a_step_in_line_shows_its_class_place_and_wait(self):
        line = queue(ticket('build-device', 4), ticket('build-device', 1, project='Other'))
        text, detail = describe(running(BUILD), line, NOW)
        self.assertEqual(text, '4th in line · compile slot · 6 min')
        self.assertIn('2 running, 2 allowed now', detail)
        self.assertEqual(describe(running(BUILD), queue(ticket('build-device', 1)), NOW)[0],
                         'Next in line · compile slot · 6 min')
        self.assertEqual(describe(running(BUILD), queue(ticket('build-device', None, reason='Game allows 1 at once')),
                                  NOW)[0], 'Held by project limit · compile slot · 6 min')
        # One step runs while another waits: the running one leads, the wait is counted.
        both = describe(running(BUILD, INSTALL), queue(ticket(INSTALL['id'], 2, work_class='device')), NOW)
        self.assertEqual(both[0], 'Build · 3 min · 1 waiting')
        self.assertIn('2nd in line · device slot', both[1])

    def test_a_busy_mac_is_named_as_what_holds_the_line(self):
        text, detail = describe(running(BUILD), queue(ticket('build-device', 1), mode='busy', allowed=1), NOW)
        self.assertEqual(text, 'Next in line · compile slot · Mac busy · 6 min')
        self.assertIn('1 of 2 allowed now because the Mac is busy', detail)

    def test_a_run_between_steps_or_starting_says_so(self):
        self.assertEqual(describe(running(), queue(), NOW)[0], 'Between steps · 20 min in')
        self.assertEqual(describe(dict(running(), status='queued'), queue(), NOW)[0], 'Starting · 20 min in')

    def test_a_failure_shows_a_short_reason_and_the_step(self):
        reason = "io.example.game: It embeds profile 1111, not the Manager's 2222."
        text, detail = describe(dict(status='failed', failed_step='build-device', error=reason), None, NOW)
        self.assertTrue(text.startswith('Failed · io.example.game: It embeds'))
        self.assertLessEqual(len(text), 70)
        self.assertEqual(detail, 'Step build-device · ' + reason)
        self.assertEqual(describe(dict(status='failed'), None, NOW), ('Failed', ''))

    def test_finished_or_reviewing_runs_keep_their_status_words(self):
        for status in ('passed', 'cancelled', 'awaiting_review', 'unknown'):
            self.assertEqual(describe(dict(status=status), queue(), NOW), ('', ''))


class RecordTests(unittest.TestCase):
    """History rows carry the steps running now and the failure reason, from the run's own files."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        history._SUMMARY_CACHE.clear()

    def run_folder(self, name, status, phases, plan_phases=()):
        folder = self.root / name
        folder.mkdir()
        (folder / 'result.json').write_text(json.dumps(dict(schema=1, status=status, project='Game', operation='Build',
                                                            started_at=ago(minutes=5), phases=phases)))
        (folder / 'plan.json').write_text(json.dumps(dict(phases=[dict(id=i, label=label) for i, label in plan_phases])))
        return folder

    def test_running_steps_and_failure_reasons_reach_the_row(self):
        self.run_folder('a-running', 'running', [
            dict(id='build-device', status='passed', seconds=3),
            dict(id='install-1', status='running', started_at=ago(minutes=2)),
            dict(id='install-2', status='queued')], [('build-device', 'Build'), ('install-1', 'Install on iPhone Duo')])
        self.run_folder('b-failed', 'failed', [
            dict(id='build-device', status='failed', exit_code=1,
                 summary='** BUILD SUCCEEDED **\n\nThe signed app does not check out: it embeds another profile.\n'),
            dict(id='install-1', status='skipped', reason='dependency did not pass')])
        rows = {Path(row['path']).parent.name: row for row in history.recent_runs(self.root)}
        self.assertEqual(rows['a-running']['steps'], [dict(id='install-1', label='Install on iPhone Duo',
                                                           status='running', started_at=ago(minutes=2))])
        self.assertEqual(rows['a-running']['project'], 'Game')
        self.assertEqual(rows['b-failed']['failed_step'], 'build-device')
        self.assertEqual(rows['b-failed']['error'], 'The signed app does not check out: it embeds another profile.')

    def test_status_reports_the_activity_and_the_runs_place_in_line(self):
        from build_manager import api
        folder = self.run_folder('c-waiting', 'running', [dict(id='build-device', status='running',
                                                                started_at=ago(minutes=1))], [('build-device', 'Build')])
        line = queue(ticket('build-device', 3), ticket('build-device', 1, project='Other'))
        with mock.patch('build_manager.scheduler.queue_snapshot', return_value=line):
            activity = api.read_status(folder)['activity']
        self.assertTrue(activity['text'].startswith('3rd in line · compile slot'))
        self.assertEqual(activity['waiting'], [{'class': 'compile', 'step': 'build-device', 'position': 3,
                                                'reason': '2 running, 2 allowed now', 'waited_seconds': 360}])


class LinePositionTests(unittest.TestCase):
    """work_queue.waiting ranks each line as admission does: priority, then age, fair share by holders."""

    def test_positions_follow_admission_order_and_skip_a_project_held_back_by_its_own_limit(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            from build_manager.scheduler import resource
            name = resource('compile')
            clock = [1000.0]
            tickets = []
            for project, priority, held_back in (('First', 'normal', False), ('Second', 'normal', False),
                                                 ('Urgent', 'high', False), ('Capped', 'normal', True)):
                place = work_queue.Ticket(directory, project=project, priority=priority, clock=lambda: clock[0],
                                          label='build-device')
                place.file(name, 'waiting', held_back=held_back)
                tickets.append(place)
                clock[0] += 10
            self.addCleanup(lambda: [place.close() for place in tickets])
            with mock.patch('build_manager.resources.HostResourceSlots') as slots, \
                    mock.patch('build_manager.scheduler.machine_settings', return_value=dict(queue=None)), \
                    mock.patch.object(work_queue.time, 'time', return_value=clock[0]):
                # A fixed time: waiting ten minutes raises a rank, and the four were not filed together.
                slots.return_value.directory = directory
                rows = work_queue.waiting(directory)
            self.assertEqual([(row['project'], row['position']) for row in rows],
                             [('Urgent', 1), ('First', 2), ('Second', 3), ('Capped', None)])
            self.assertTrue(all(row['pid'] == os.getpid() and row['step'] == 'build-device' for row in rows))


class HomeRowTests(unittest.TestCase):
    def test_the_project_list_row_shows_the_activity_and_its_tooltip_the_detail(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from build_manager.home_ui import NAME_COLUMN, RESULT_COLUMN, HomeView, ProjectItem
        from build_manager.registry import Registry
        QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temp:
            home = HomeView(Registry(Path(temp) / 'registry'))
            self.addCleanup(home.deleteLater)
            home.timer.stop()
            home.projects.clear()
            for key in ('waiting', 'failed', 'review'):
                item = ProjectItem()
                item.setData(NAME_COLUMN, Qt.ItemDataRole.UserRole, key)
                home.projects.addItem(item)
            now = datetime.now(timezone.utc)
            home.queue = queue(ticket('build-device', 4, project='Game', waited=400), mode='busy', allowed=1)
            home.history = dict(
                waiting=[dict(running(dict(BUILD, started_at=now.isoformat())), operation='Build and deliver',
                              started_at=now.isoformat())],
                failed=[dict(status='failed', operation='Build', started_at=now.isoformat(),
                             failed_step='build-device', error='The signed app does not check out.')],
                review=[dict(status='awaiting_review', operation='Deliver', started_at=now.isoformat())])
            home.update_items()
            rows = {home.projects.item(i).data(NAME_COLUMN, Qt.ItemDataRole.UserRole): home.projects.item(i)
                    for i in range(home.projects.count())}
            self.assertEqual(rows['waiting'].text(RESULT_COLUMN), '4th in line · compile slot · Mac busy · 6 min')
            self.assertIn('1 of 2 allowed now because the Mac is busy', rows['waiting'].toolTip(RESULT_COLUMN))
            from build_manager.home_ui import DOT_COLOURS
            self.assertEqual(home.dots[DOT_COLOURS[None]].cacheKey(), rows['waiting'].icon(RESULT_COLUMN).cacheKey())
            self.assertEqual(home.dots[DOT_COLOURS['failed']].cacheKey(), rows['failed'].icon(RESULT_COLUMN).cacheKey())
            self.assertEqual(rows['failed'].text(RESULT_COLUMN), 'Failed · The signed app does not check out.')
            self.assertIn('Step build-device', rows['failed'].toolTip(RESULT_COLUMN))
            self.assertEqual(rows['review'].text(RESULT_COLUMN), 'Needs approval')


if __name__ == '__main__':
    unittest.main()


WAIT = dict(device='YAGI-IPAD', action='Unlock YAGI-IPAD and keep it awake', reason='not_unlocked_recently',
            since=ago(minutes=4))


class DeviceWaitTests(unittest.TestCase):
    """A step waiting for someone to unlock a device says so first, and its dot asks for attention."""

    def test_a_step_waiting_for_an_unlock_leads_with_the_device(self):
        from build_manager.run_activity import waiting_for_device
        waiting = dict(INSTALL, device_wait=WAIT)
        text, detail = describe(running(BUILD, waiting), queue(), NOW)
        self.assertEqual(text, 'Waiting for unlock · YAGI-IPAD · 4 min +1')
        self.assertIn('Install on iPhone Duo · install-ios-device-1-iPhone-Duo · 1 min '
                      '(Unlock YAGI-IPAD and keep it awake to continue the install)', detail)
        self.assertTrue(waiting_for_device(running(BUILD, waiting)))
        self.assertFalse(waiting_for_device(running(BUILD, INSTALL)))
        self.assertFalse(waiting_for_device(dict(running(waiting), status='failed')))
        self.assertEqual(describe(running(INSTALL), queue(), NOW)[0], 'Install on iPhone Duo · 1 min')

    def test_the_saved_wait_reaches_status_and_the_project_list(self):
        from build_manager import api
        with TemporaryDirectory() as temp:
            folder = Path(temp) / 'run'
            folder.mkdir()
            (folder / 'result.json').write_text(json.dumps(dict(schema=1, status='running', project='Game',
                started_at=ago(minutes=5), phases=[dict(id='install-1', status='running', started_at=ago(minutes=5),
                                                        device_wait=WAIT)])))
            (folder / 'plan.json').write_text(json.dumps(dict(phases=[dict(id='install-1', label='Install on iPad')])))
            with mock.patch('build_manager.scheduler.queue_snapshot', return_value=queue()):
                activity = api.read_status(folder)['activity']
        self.assertTrue(activity['text'].startswith('Waiting for unlock · YAGI-IPAD · '))  # elapsed on the real clock
        self.assertEqual(activity['devices'], [dict(step='install-1', **WAIT)])


class SavedDeviceWaitTests(unittest.TestCase):
    """The executor puts a running step's wait on its saved row, and takes it off when the device is back."""

    def test_waiting_and_ready_notices_set_and_clear_the_saved_wait(self):
        from types import SimpleNamespace
        from build_manager.executor import Executor
        executor = Executor()
        saves = []
        recorder = SimpleNamespace(save=lambda: saves.append(1))
        rows = {'install-1': dict(id='install-1', status='running'), 'done': dict(id='done', status='passed')}
        phase = SimpleNamespace(id='install-1')
        events = []
        notice = dict(kind='waiting_for_device', device='YAGI-IPAD', udid='UDID-1', reason='not_unlocked_recently',
                      action='Unlock YAGI-IPAD and keep it awake', wait_seconds=600)
        executor.device_notice(phase, {}, notice, events.append)
        executor.save_device_waits(rows, recorder)
        self.assertEqual(rows['install-1']['device_wait']['device'], 'YAGI-IPAD')
        self.assertEqual(rows['install-1']['device_wait']['action'], 'Unlock YAGI-IPAD and keep it awake')
        self.assertEqual((len(saves), [event['type'] for event in events]), (1, ['waiting_for_device']))
        executor.save_device_waits(rows, recorder)  # nothing new: no extra save
        self.assertEqual(len(saves), 1)
        executor.device_notice(phase, {}, dict(notice, kind='device_ready', wait_seconds=0), events.append)
        executor.save_device_waits(rows, recorder)
        self.assertNotIn('device_wait', rows['install-1'])
        self.assertEqual(len(saves), 2)
        # Waiting again later saves the wait again, but announces the device only once per run.
        executor.device_notice(phase, {}, notice, events.append)
        executor.save_device_waits(rows, recorder)
        self.assertIn('device_wait', rows['install-1'])
        self.assertEqual([event['type'] for event in events], ['waiting_for_device'])
        # A notice for a step that is no longer running changes nothing.
        executor.device_notice(SimpleNamespace(id='done'), {}, notice, events.append)
        executor.save_device_waits(rows, recorder)
        self.assertNotIn('device_wait', rows['done'])
