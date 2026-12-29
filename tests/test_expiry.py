# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Expiry warnings and optional notifications say only what is new and near."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import expiry, notifications

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)


def ago(days):
    return (NOW - timedelta(days=days)).isoformat()


class ExpiryTests(unittest.TestCase):
    def upload(self, root, name, days, status='passed'):
        run = Path(root) / name
        run.mkdir()
        (run / 'plan.json').write_text(json.dumps(dict(journey=dict(destinations=dict(testflight=dict(steps=['send']))))))
        (run / 'result.json').write_text(json.dumps(dict(phases=[dict(id='send', status=status, finished_at=ago(days))])))
        return dict(path=str(run / 'result.json'), started_at=ago(days))

    def test_the_newest_completed_testflight_upload_decides(self):
        with TemporaryDirectory() as root:
            old, failed = self.upload(root, 'old', 80), self.upload(root, 'failed', 2, 'failed')
            self.assertIn('expires in 10 days', expiry.testflight_note([failed, old], NOW))
            self.assertEqual(expiry.testflight_note([self.upload(root, 'new', 3), old], NOW), '')
            self.assertEqual(expiry.testflight_note([self.upload(root, 'ancient', 200)], NOW), '')

    def test_a_renewed_store_profile_says_nothing(self):
        def profile(days, kind='app-store'):
            return dict(kind=kind, app_id='TEAM.org.app', expires=NOW + timedelta(days=days))
        self.assertIn('expires in 12 days', expiry.profile_notes(['org.app'], [profile(12)], NOW)[0])
        self.assertEqual(expiry.profile_notes(['org.app'], [profile(12), profile(300)], NOW), [])
        self.assertEqual(expiry.profile_notes(['org.app'], [profile(12, 'development')], NOW), [])
        self.assertEqual(expiry.profile_notes(['org.app'], [profile(-200)], NOW), [])

    def test_words_for_days(self):
        self.assertEqual([expiry.left_text(days) for days in (-1, 0, 1, 5)],
                         ['expired', 'expires today', 'expires tomorrow', 'expires in 5 days'])
        self.assertIsNone(expiry.days_left(''))
        self.assertIsNone(expiry.days_left('soon'))


class NotificationTests(unittest.TestCase):
    def test_only_a_change_is_announced_and_a_runs_own_installs_stay_quiet(self):
        def notices(before, **row):
            return notifications.transfer_notices(before, [dict(dict(id='a', project='App', device_name='Duo'), **row)])
        self.assertEqual(notices({'a': 'copying'}, state='installed', request='a'), [('App', 'Installed on Duo.')])
        self.assertEqual(notices({'a': 'installed'}, state='installed', request='a'), [])
        self.assertEqual(notices({}, state='failed', request='a'), [])
        self.assertEqual(notices({'a': 'copying'}, state='installed'), [])
        self.assertEqual(notices({'a': 'copying'}, state='waiting', detail='Unlock Duo.'), [('App is waiting', 'Unlock Duo.')])
        self.assertEqual(notices({'a': 'copying'}, state='cancelled', request='a'), [])

    def test_a_finished_run_is_announced_once_and_nothing_while_off(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        sent, live = [], [dict(id='r', project='App', operation='Build', output='/run')]
        with mock.patch('build_manager.activity.live_runs', side_effect=lambda: list(live)), \
                mock.patch('build_manager.activity.transfers', return_value=[]), \
                mock.patch('build_manager.history.saved_row', return_value=dict(status='failed')), \
                mock.patch.object(notifications, 'enabled', return_value=True) as on:
            notifier = notifications.Notifier('/config', send=lambda *words: sent.append(words))
            self.addCleanup(notifier.deleteLater)
            notifier.timer.stop()
            notifier.look()
            live.clear()
            notifier.look()
            notifier.look()
            self.assertEqual(sent, [('App', 'Failed: Build.')])
            live.append(dict(id='s', project='App', operation='Build', output='/run'))
            notifier.look()
            on.return_value = False
            live.clear()
            notifier.look()
            self.assertEqual(len(sent), 1)


if __name__ == '__main__':
    unittest.main()
