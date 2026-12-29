# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Transfers and runs announce themselves to every window, whichever process started them."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock

from build_manager import activity, device_install


class ActivityTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        patch = mock.patch.dict(os.environ, {activity.OVERRIDE: str(self.root)})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_record_is_live_until_closed_and_interrupted_once_its_process_is_gone(self):
        record = activity.Record(activity.TRANSFERS, state='copying', device='phone', app='com.example')
        self.assertTrue(activity.read(activity.TRANSFERS)[0]['live'])
        self.assertTrue(activity.busy('phone', 'com.example'))
        self.assertFalse(activity.busy('phone', 'com.other'))
        silent = lambda: time.time() + activity.SILENT + 1
        self.assertEqual(activity.read(activity.TRANSFERS, clock=silent)[0]['state'], 'interrupted')
        with mock.patch.object(activity, 'process_exists', return_value=False):
            self.assertEqual(activity.read(activity.TRANSFERS)[0]['state'], 'interrupted')
        record.close(keep=True, state='installed')
        row, = activity.read(activity.TRANSFERS)
        self.assertEqual((row['live'], row['state']), (False, 'installed'))
        activity.clear_finished()
        self.assertEqual(activity.read(activity.TRANSFERS), [])

    def test_clearing_keeps_a_live_transfer(self):
        record = activity.Record(activity.TRANSFERS, state='copying')
        self.addCleanup(record.close)
        activity.clear_finished()
        self.assertEqual(len(activity.read(activity.TRANSFERS)), 1)

    def test_an_installers_record_replaces_the_request_and_the_runs_own_report(self):
        request = activity.Record(activity.TRANSFERS, state='preparing')
        install = activity.Record(activity.TRANSFERS, state='copying', parent=request.values['id'], operation_id='op')
        for record in (request, install):
            self.addCleanup(record.close)
        seen = [dict(id='x', operation_id='op', live=True, started_at=''),
                dict(id='y', operation_id='other', live=True, started_at='')]
        self.assertEqual({row['id'] for row in activity.transfers(runs=seen)}, {install.values['id'], 'y'})

    def test_a_cancel_request_reaches_the_process_that_owns_the_transfer(self):
        record = activity.Record(activity.TRANSFERS, state='copying', request=True)
        stop = activity.Stop(record)
        self.addCleanup(stop.close)
        self.assertFalse(stop.is_set())
        activity.request_cancel(record.values['id'])
        self.assertTrue(stop.event.wait(3))
        record.close(keep=True, state='cancelled')
        self.assertEqual([path.suffix for path in (self.root / 'transfers').iterdir()], ['.json'])
        with self.assertRaisesRegex(ValueError, 'no longer running'):
            activity.request_cancel(record.values['id'])
        with self.assertRaises(ValueError):
            activity.request_cancel('../elsewhere')

    def test_a_runs_own_install_cannot_be_cancelled_here(self):
        record = activity.Record(activity.TRANSFERS, state='copying')
        self.addCleanup(record.close)
        with self.assertRaisesRegex(ValueError, 'Cancel the run'):
            activity.request_cancel(record.values['id'])

    def test_a_stopped_installer_shows_how_its_request_ended_and_where(self):
        request = activity.Record(activity.TRANSFERS, state='preparing', request=True, run='/runs/one', device_name='Duo')
        install = activity.Record(activity.TRANSFERS, state='copying', parent=request.values['id'], app='one')
        row, = activity.transfers()
        self.assertEqual((row['run'], row['device_name'], row['request']), ('/runs/one', 'Duo', request.values['id']))
        request.close(keep=True, state='cancelled', detail='Cancelled.')
        install.stopped.set()
        row, = activity.transfers()
        self.assertEqual((row['state'], row['detail'], row['live']), ('cancelled', 'Cancelled.', False))

    def test_a_running_reports_install_is_listed_without_a_record_of_its_own(self):
        run = self.root / 'run'
        run.mkdir()
        (run / 'plan.json').write_text(json.dumps(dict(phases=[
            dict(id='send', effect='deploy', argv=['tool', '--device', 'phone', '--package', '/x/App.ipa']),
            dict(id='build', effect='build', argv=['tool', '--device', 'phone'])])))
        (run / 'result.json').write_text(json.dumps(dict(project='Example', phases=[
            dict(id='send', status='running', operation_id='op'), dict(id='build', status='running')])))
        row, = activity.run_transfers([dict(path=str(run / 'result.json'), status='running')])
        self.assertEqual((row['device'], row['package'], row['project']), ('phone', 'App.ipa', 'Example'))
        self.assertEqual(activity.run_transfers([dict(path=str(run / 'result.json'), status='running', live=False)]), [])

    def test_a_running_record_whose_lock_is_free_is_not_alive(self):
        from commonUtils.persistence.locking import file_lock
        result = self.root / 'result.json'
        self.assertTrue(activity.run_alive(result))  # no lock file: believe the report
        lock = self.root / 'supervisor.lock'
        lock.touch()
        self.assertFalse(activity.run_alive(result))
        with file_lock(lock, timeout=0):
            self.assertTrue(activity.run_alive(result))

    def test_a_failed_install_keeps_its_reason(self):
        error = subprocess.CalledProcessError(1, ['devicectl'], stderr='noise\nERROR: not signed for it\nmore')
        with mock.patch.object(device_install, '_install', side_effect=error), \
                self.assertRaises(subprocess.CalledProcessError):
            device_install.install('ios', '00008027-001511563611002E', self.root / 'App.ipa', self.root / 'r.json')
        row, = activity.read(activity.TRANSFERS)
        self.assertEqual((row['state'], row['detail']), ('failed', 'ERROR: not signed for it'))

    def test_a_changed_package_is_refused_before_anything_is_sent(self):
        package = self.root / 'App.apk'
        package.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'changed since it was chosen'):
            device_install.install('android', 'f5f78ef1', package, self.root / 'r.json', sha256='0' * 64)
        self.assertFalse((self.root / 'r.attempt.json').exists())

    def test_off_writes_nothing(self):
        with mock.patch.dict(os.environ, {activity.OVERRIDE: 'off'}):
            with activity.Record(activity.RUNS, state='running'):
                self.assertEqual(activity.live_runs(), [])


if __name__ == '__main__':
    unittest.main()
