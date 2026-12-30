# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""An iOS install whose connection drops is checked on the device, then copied again within its step."""
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest import mock

from build_manager import device_install
from build_manager.apple_devices import device_json

DEVICE = '00008130-001C30122612001C'
APP = Path('/prepared/Kyodai.app')
IDENTITY = dict(bundleIdentifier='org.example', version='1.0', bundleVersion='3')
OLD = 'file:///private/var/containers/Bundle/Application/77BCC61B/Kyodai.app/'
NEW = 'file:///private/var/containers/Bundle/Application/0F3A9E21/Kyodai.app/'
TUNNEL = ('The tunnel connection failed while the system tried to connect to the device. '
          '(com.apple.dt.RemotePairingError error 4 (0x04))\n')
XPC = 'Connection invalid (IXRemoteErrorDomain error 6 (0x06))\n'
GONE = ('ERROR: The device disconnected immediately after connecting. '
        '(com.apple.dt.CoreDeviceError error 4000 (0xFA0))\n')


def failure(stderr):
    return subprocess.CalledProcessError(1, ['xcrun', 'devicectl'], stderr=stderr)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class ReconnectTests(unittest.TestCase):
    def install(self, outcomes, installed=None, ready=None, drop_after=60, previous=device_install.UNREAD):
        """Run coredevice_install with devicectl install answering each outcome in turn."""
        clock = Clock()
        calls = []

        def fake(arguments, **options):
            calls.append(options)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, (int, float)):
                clock.now += outcome
                return {}
            clock.now += drop_after
            raise outcome

        with mock.patch('build_manager.apple_devices.device_json', side_effect=fake), \
                mock.patch.object(device_install, 'ios_ready', side_effect=ready) as readiness, \
                mock.patch.object(device_install, 'ios_installed', return_value=installed) as listed, \
                mock.patch.object(device_install, 'device_name', return_value='YAGI-IPAD'), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as output, \
                mock.patch('sys.stderr', new_callable=io.StringIO) as errors:
            try:
                result = device_install.coredevice_install(DEVICE, APP, IDENTITY, previous,
                                                           clock=clock, sleep=clock.sleep)
            except Exception as error:
                result = error
        self.output = output.getvalue()
        return result, calls, readiness, listed, errors.getvalue()

    def test_a_dropped_install_is_copied_again_after_the_device_reconnects(self):
        result, calls, readiness, listed, errors = self.install([failure(TUNNEL), failure(GONE), 90])
        self.assertEqual(result, 3)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(call['keep_errors'] for call in calls))
        self.assertEqual(readiness.call_count, 2)
        self.assertEqual(listed.call_count, 2)
        self.assertIn('attempt 3 of 3', errors)
        self.assertEqual(self.output, '')  # Back at once: nobody is asked to do anything.

    def test_an_app_that_arrived_before_the_drop_is_not_copied_again(self):
        result, calls, _, _, errors = self.install([failure(TUNNEL)], installed=dict(IDENTITY, url=NEW),
                                                   previous=dict(IDENTITY, url=OLD))
        self.assertEqual((result, len(calls)), (1, 1))
        self.assertIn('finished installing', errors)
        result, calls, *_ = self.install([failure(TUNNEL)], installed=dict(IDENTITY, url=NEW), previous=None)
        self.assertEqual((result, len(calls)), (1, 1))

    def test_the_old_copy_with_the_same_version_is_not_taken_for_the_new_one(self):
        # Portal 2's builds all read 0.1 (1): after a drop the old app matched and stayed.
        result, calls, *_ = self.install([failure(TUNNEL), 90], installed=dict(IDENTITY, url=OLD),
                                         previous=dict(IDENTITY, url=OLD))
        self.assertEqual((result, len(calls)), (2, 2))

    def test_without_a_listing_from_before_the_app_is_copied_again(self):
        result, calls, *_ = self.install([failure(TUNNEL), 90], installed=dict(IDENTITY, url=NEW))
        self.assertEqual((result, len(calls)), (2, 2))
        result, calls, *_ = self.install([failure(TUNNEL), 90], installed=dict(IDENTITY),
                                         previous=dict(IDENTITY, url=OLD))
        self.assertEqual((result, len(calls)), (2, 2))

    def test_the_listing_before_the_install_tells_absent_from_unreadable(self):
        with mock.patch.object(device_install, 'ios_installed', return_value=None):
            self.assertIsNone(device_install.listed_before(DEVICE, 'org.example'))
        with mock.patch.object(device_install, 'ios_installed', side_effect=RuntimeError('unreadable')):
            self.assertIs(device_install.listed_before(DEVICE, 'org.example'), device_install.UNREAD)

    def test_an_older_build_on_the_device_is_replaced(self):
        result, calls, *_ = self.install([failure(TUNNEL), 90], installed=dict(IDENTITY, bundleVersion='2'))
        self.assertEqual((result, len(calls)), (2, 2))

    def test_other_failures_are_reported_at_once(self):
        refused = failure('The application could not be verified. (MIInstallerErrorDomain error 13)\n')
        result, calls, readiness, *_ = self.install([refused])
        self.assertIs(result, refused)
        self.assertEqual(len(calls), 1)
        readiness.assert_not_called()

    def test_a_stalled_copy_is_checked_and_copied_again_like_a_drop(self):
        from build_manager.install_progress import Stalled
        stalled = Stalled('The copy stalled: almost nothing was sent.')
        result, calls, readiness, listed, errors = self.install([stalled, 90])
        self.assertEqual((result, len(calls), listed.call_count), (2, 2, 1))
        self.assertIn('The copy stalled', errors)
        self.assertNotIn('dropped', errors)
        self.assertTrue(all(callable(call['watch']) for call in calls))
        result, calls, *_ = self.install([stalled], installed=dict(IDENTITY, url=NEW), previous=dict(IDENTITY, url=OLD))
        self.assertEqual((result, len(calls)), (1, 1))  # it had arrived after all
        result, calls, *_ = self.install([stalled] * 3)
        self.assertIs(result, stalled)
        self.assertEqual(device_install.failure_text(result), 'The copy stalled: almost nothing was sent.')

    def test_attempts_and_time_are_bounded(self):
        result, calls, *_ = self.install([failure(TUNNEL)] * 3)
        self.assertIsInstance(result, subprocess.CalledProcessError)
        self.assertEqual(len(calls), 3)
        # Each copy gets only the time left in the planned step: 840 s, then 840 - 300 - 5.
        result, calls, *_ = self.install([failure(TUNNEL), 60], drop_after=300)
        self.assertEqual((result, [call['timeout'] for call in calls]), (2, [840, 535]))

    def test_no_retry_when_too_little_time_is_left(self):
        def late(arguments, **options):
            clock.now = device_install.INSTALL_BUDGET - device_install.RETRY_ROOM + 1
            raise failure(TUNNEL)

        clock = Clock()
        with mock.patch('build_manager.apple_devices.device_json', side_effect=late) as copied, \
                mock.patch.object(device_install, 'ios_ready') as readiness, \
                mock.patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(subprocess.CalledProcessError):
                device_install.coredevice_install(DEVICE, APP, IDENTITY, clock=clock, sleep=clock.sleep)
        copied.assert_called_once()
        readiness.assert_not_called()

    def test_a_device_that_stays_away_ends_the_step_as_unverified(self):
        away = device_install.DeviceUnavailable('Waiting for the iOS device connection.')
        result, calls, readiness, listed, _ = self.install([failure(TUNNEL)], ready=away)
        self.assertIsInstance(result, RuntimeError)
        self.assertRegex(str(result), 'did not come back; check whether the app was installed')
        self.assertEqual(len(calls), 1)
        self.assertGreater(readiness.call_count, 10)
        listed.assert_not_called()
        # Asked once to wake it, however long it stays away.
        self.assertEqual(self.output.count('Unlock YAGI-IPAD to continue the install: it is asleep'), 1)
        self.assertEqual(self.output.count('"kind": "waiting_for_device"'), 1)


class KeptErrorTests(unittest.TestCase):
    def test_devicectl_errors_are_relayed_and_kept_on_the_failure(self):
        def run(argv, **options):
            self.assertEqual(options['stderr'], subprocess.PIPE)
            self.assertTrue(options['text'])
            raise subprocess.CalledProcessError(1, argv, stderr=TUNNEL)

        with mock.patch('build_manager.apple_devices.subprocess.run', side_effect=run), \
                mock.patch('sys.stderr', new_callable=io.StringIO) as errors:
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                device_json(['device', 'install', 'app', '--device', DEVICE, str(APP)], keep_errors=True)
        self.assertEqual(caught.exception.stderr, TUNNEL)
        self.assertEqual(errors.getvalue(), TUNNEL)
        self.assertTrue(device_install.dropped(caught.exception))
        self.assertTrue(all(device_install.dropped(failure(text)) for text in (TUNNEL, XPC, GONE)))

    def test_messages_from_a_successful_run_are_passed_on(self):
        def run(argv, **options):
            Path(argv[-1]).write_text(json.dumps({'info': {'outcome': 'success'}, 'result': {}}), encoding='utf-8')
            return subprocess.CompletedProcess(argv, 0, None, 'note\n')

        with mock.patch('build_manager.apple_devices.subprocess.run', side_effect=run), \
                mock.patch('sys.stderr', new_callable=io.StringIO) as errors:
            self.assertEqual(device_json(['list', 'devices'], keep_errors=True), {})
        self.assertEqual(errors.getvalue(), 'note\n')

    def test_without_keep_errors_devicectl_writes_straight_to_the_log(self):
        def run(argv, **options):
            self.assertNotIn('stderr', options)
            raise subprocess.CalledProcessError(1, argv)

        with mock.patch('build_manager.apple_devices.subprocess.run', side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                device_json(['list', 'devices'])
        self.assertFalse(device_install.dropped(caught.exception))


if __name__ == '__main__':
    unittest.main()
