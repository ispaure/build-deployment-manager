# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""An iOS install is always tried first; only a refusal for being locked, or a device gone, waits.

devicectl is stubbed where the Manager calls it (apple_devices.device_json) with
the shapes Xcode returns for ``list devices``, ``device info lockState`` and
``device install app``, so the real classification and wait code runs. Every
test here also fails if the install starts any process of its own: no desktop
notification, popup or sound, in the CLI or in the Manager window.
"""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import Executor, Phase, Plan
from build_manager import cli, device_install
from build_manager.api import summarize_run_report
from build_manager.device_notice import (PREFIX, WAIT_ENVIRONMENT, device_wait, notice_line,
                                         parse_device_notice)
from build_manager.device_retry import candidates, prepare

UDID = '00008027-001511563611002E'
APP = Path('/prepared/Portal2.app')
IDENTITY = dict(bundleIdentifier='org.example.portal2', version='1.0', bundleVersion='3')
# What devicectl printed when Portal 2 could not install on a locked iPad (2026-12-21).
LOCKED_TEXT = ('ERROR: The operation failed because the device was still locked. '
               '(com.apple.dt.CoreDeviceError error 10003 (0x2713))\n'
               '       AssertableDeviceState = com.apple.coredevice.remoteServiceDiscoveryTrustedConnectivityAvailable\n'
               '       ----------------------------------------\n'
               '           The device has not been unlocked recently (com.apple.dt.RemotePairingError error 1016 (0x3F8))\n')
TUNNEL = ('The tunnel connection failed while the system tried to connect to the device. '
          '(com.apple.dt.RemotePairingError error 4 (0x04))\n')
SIGNING = 'The application could not be verified. (MIInstallerErrorDomain error 13)\n'

LOCKED = dict(passcodeRequired=True, unlockedSinceBoot=True)
UNLOCKED = dict(passcodeRequired=False, unlockedSinceBoot=True)
JUST_BOOTED = dict(passcodeRequired=True, unlockedSinceBoot=False)
ASLEEP = 'asleep'  # listed, but its tunnel is unavailable
SILENT = 'silent'  # listed and its tunnel looks fine, but lockState gets no answer


def failure(stderr):
    return subprocess.CalledProcessError(1, ['xcrun', 'devicectl'], stderr=stderr)


def notices(text):
    return [parse_device_notice(line) for line in text.splitlines() if line.startswith(PREFIX)]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeDevicectl:
    """Answers device_json like devicectl would for one paired iPad named YAGI-IPAD.

    ``states`` gives the device's state at each check, which starts by listing
    devices (the last state repeats). ``installs`` gives each ``device install
    app`` outcome (None succeeds; a CalledProcessError is raised) and
    ``seconds`` how long each takes (the last value repeats).
    """

    def __init__(self, clock, states, installs=(None,), seconds=(20,)):
        self.clock, self.states, self.installs, self.seconds = clock, list(states), list(installs), list(seconds)
        self.polls = self.lock_reads = self.copies = 0
        self.current = None

    def __call__(self, arguments, **options):
        if arguments[:2] == ['list', 'devices']:
            self.current = self.states[min(self.polls, len(self.states) - 1)]
            self.polls += 1
            tunnel = 'unavailable' if self.current == ASLEEP else 'disconnected'
            return dict(devices=[dict(
                identifier='6AA96094-D614-56F8-BF22-7827E0D388AA',
                hardwareProperties=dict(udid=UDID, platform='iOS', deviceType='iPad', reality='physical'),
                deviceProperties=dict(name='YAGI-IPAD', bootState='booted'),
                connectionProperties=dict(transportType='localNetwork', tunnelState=tunnel, pairingState='paired'))])
        if arguments[:3] == ['device', 'info', 'apps']:
            return dict(apps=[])  # what is installed before the copy, read while preparing it
        if arguments[:3] == ['device', 'info', 'lockState']:
            self.lock_reads += 1
            if self.current in (ASLEEP, SILENT):
                raise subprocess.CalledProcessError(1, ['xcrun', 'devicectl'])
            return dict(deviceIdentifier='6AA96094-D614-56F8-BF22-7827E0D388AA', **self.current)
        if arguments[:3] == ['device', 'install', 'app']:
            outcome = self.installs[min(self.copies, len(self.installs) - 1)]
            self.clock.now += self.seconds[min(self.copies, len(self.seconds) - 1)]
            self.copies += 1
            if outcome is not None:
                raise outcome
            return {}
        raise AssertionError('unexpected devicectl call: ' + ' '.join(arguments))


def no_process(*args, **kwargs):
    raise AssertionError('The install started a process of its own: ' + repr(args[:1]))


class Fixture(unittest.TestCase):
    """A Manager window run (no wait setting), unless a test sets the CLI's."""

    def setUp(self):
        self.clock = Clock()
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(WAIT_ENVIRONMENT, None)
        self.output = io.StringIO()
        for patcher in (mock.patch('sys.stdout', new=self.output), mock.patch('sys.stderr', new=io.StringIO()),
                        mock.patch('subprocess.run', side_effect=no_process),
                        mock.patch('subprocess.Popen', side_effect=no_process),
                        mock.patch('os.system', side_effect=no_process)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def copy(self, devicectl, *, installed=None):
        """Run coredevice_install against the fake devicectl, as the install step does."""
        with mock.patch('build_manager.apple_devices.device_json', side_effect=devicectl), \
                mock.patch.object(device_install, 'ios_installed', return_value=installed):
            try:
                return device_install.coredevice_install(UDID, APP, IDENTITY, clock=self.clock, sleep=self.clock.sleep)
            except Exception as error:
                return error


class TryFirstTests(Fixture):
    """Never held back for being locked: the install is tried first, every time."""

    def test_a_locked_device_whose_install_succeeds_goes_straight_through(self):
        # Like the locked iPhone Duo that accepted four installs over Wi-Fi.
        devicectl = FakeDevicectl(self.clock, [LOCKED], [None])
        self.assertEqual(self.copy(devicectl), 1)
        self.assertEqual((devicectl.polls, devicectl.lock_reads), (0, 0))  # lockState is not even read
        self.assertEqual(self.output.getvalue(), '')  # no notice
        self.assertEqual(self.clock.now, 20)  # no wait

    def test_preparing_the_install_never_reads_the_lock_state(self):
        for state in (LOCKED, JUST_BOOTED):
            with self.subTest(state=state):
                devicectl = FakeDevicectl(self.clock, [state])
                with mock.patch('build_manager.apple_devices.device_json', side_effect=devicectl), \
                        mock.patch.object(device_install, 'extract_app', return_value=APP), \
                        mock.patch.object(device_install, 'ios_identity', return_value=dict(IDENTITY)):
                    prepared = next(device_install.ios_install(UDID, '/prepared/app.zip', clock=self.clock,
                                                               sleep=self.clock.sleep))
                self.assertEqual(prepared['transport'], 'coredevice')
                self.assertEqual(devicectl.lock_reads, 0)
                self.assertEqual((self.output.getvalue(), self.clock.now), ('', 0))

    def test_other_install_failures_still_end_the_step_at_once(self):
        refused_signature = failure(SIGNING)
        devicectl = FakeDevicectl(self.clock, [LOCKED], [refused_signature])
        self.assertIs(self.copy(devicectl), refused_signature)
        self.assertEqual((devicectl.copies, devicectl.lock_reads, self.output.getvalue()), (1, 0, ''))

    def test_lock_refusals_are_told_apart_from_dropped_connections(self):
        self.assertTrue(device_install.refused(failure(LOCKED_TEXT)))
        self.assertFalse(device_install.dropped(failure(LOCKED_TEXT)))
        self.assertTrue(device_install.dropped(failure(TUNNEL)))
        self.assertFalse(device_install.refused(failure(TUNNEL)))
        self.assertFalse(device_install.refused(failure(SIGNING)))


class AfterRefusalTests(Fixture):
    """devicectl refused because the device has not been unlocked recently."""

    def test_a_locked_ipad_is_unlocked_and_the_install_continues(self):
        # The lock state read at the refusal says locked; the person unlocks it about 45 s later.
        devicectl = FakeDevicectl(self.clock, [LOCKED, LOCKED, LOCKED, UNLOCKED], [failure(LOCKED_TEXT), None])
        self.assertEqual(self.copy(devicectl), 2)
        text = self.output.getvalue()
        self.assertEqual(text.count('Unlock YAGI-IPAD to continue the install:'), 1)
        self.assertIn('Waiting up to 10 minutes.', text)
        waited = dict(device='YAGI-IPAD', udid=UDID, reason='not_unlocked_recently',
                      action='Unlock YAGI-IPAD and keep it awake')
        # Asked once; once unlocked, the step says it goes on, so the saved run stops showing a wait.
        self.assertEqual(notices(text), [dict(kind='waiting_for_device', wait_seconds=600, **waited),
                                         dict(kind='device_ready', wait_seconds=0, **waited)])
        self.assertIn('Trying the install on YAGI-IPAD again.', text)
        # The refusal is not a dropped connection: no reconnect wait and no copy attempt is used up.
        self.assertNotIn('attempt 2 of 3', text)
        self.assertEqual(self.clock.now, 20 + 3 * device_install.UNLOCK_POLL + 20)

    def test_the_lock_state_is_only_a_hint(self):
        # lockState never says unlocked, yet the device takes the install a minute later.
        devicectl = FakeDevicectl(self.clock, [LOCKED], [failure(LOCKED_TEXT), None])
        self.assertEqual(self.copy(devicectl), 2)
        self.assertEqual(self.clock.now, 20 + device_install.LOCKED_RETRY + 20)
        # Tried on a timer while it still says locked: still waited for, so no "ready" notice.
        self.assertEqual([notice['kind'] for notice in notices(self.output.getvalue())], ['waiting_for_device'])

    def test_an_ipad_that_is_never_unlocked_is_asked_for_once_and_ends_as_not_installed(self):
        devicectl = FakeDevicectl(self.clock, [LOCKED], [failure(LOCKED_TEXT)])
        result = self.copy(devicectl)
        self.assertIsInstance(result, device_install.NotInstalled)
        self.assertRegex(str(result), 'YAGI-IPAD stayed locked, and it refuses installs over the network')
        self.assertRegex(str(result), 'Waited 10 minutes; Nothing was installed. Unlock it, then resume the run')
        # Tried again about once a minute, but the person is asked only once.
        self.assertGreaterEqual(devicectl.copies, 8)
        text = self.output.getvalue()
        self.assertEqual(text.count('Unlock YAGI-IPAD to continue the install'), 1)
        self.assertEqual([notice['kind'] for notice in notices(text)], ['waiting_for_device', 'device_not_ready'])
        # Bounded: one wait of UNLOCK_WAIT from the first refusal, plus the last refused copy.
        self.assertLessEqual(self.clock.now, 20 + device_install.UNLOCK_WAIT + 20)

    def test_the_cli_returns_at_once_with_what_to_do(self):
        os.environ[WAIT_ENVIRONMENT] = '0'
        devicectl = FakeDevicectl(self.clock, [LOCKED], [failure(LOCKED_TEXT)])
        result = self.copy(devicectl)
        self.assertIsInstance(result, device_install.NotInstalled)
        self.assertNotIn('Waited', str(result))
        self.assertEqual((self.clock.now, devicectl.copies, devicectl.lock_reads), (20, 1, 1))
        text = self.output.getvalue()
        self.assertIn('Not waiting in this run; unlock it, then resume the run.', text)
        self.assertEqual([(notice['kind'], notice['reason'], notice['wait_seconds']) for notice in notices(text)],
                         [('waiting_for_device', 'not_unlocked_recently', 0),
                          ('device_not_ready', 'not_unlocked_recently', 0)])

    def test_an_unreachable_device_is_not_tried_until_it_is_back(self):
        # Asleep for 105 s (longer than LOCKED_RETRY): no copy is attempted until it is reachable.
        devicectl = FakeDevicectl(self.clock, [ASLEEP] * 8 + [UNLOCKED], [failure(LOCKED_TEXT), None])
        self.assertEqual(self.copy(devicectl), 2)
        self.assertEqual(self.clock.now, 20 + 8 * device_install.UNLOCK_POLL + 20)
        self.assertEqual([(notice['kind'], notice['reason']) for notice in notices(self.output.getvalue())],
                         [('waiting_for_device', 'unreachable'), ('device_ready', 'unreachable')])
        self.assertIn('Wake and unlock YAGI-IPAD', self.output.getvalue())

    def test_a_restarted_ipad_is_asked_for_its_first_unlock(self):
        devicectl = FakeDevicectl(self.clock, [JUST_BOOTED, JUST_BOOTED, UNLOCKED], [failure(LOCKED_TEXT), None])
        self.assertEqual(self.copy(devicectl), 2)
        self.assertEqual([(notice['kind'], notice['reason']) for notice in notices(self.output.getvalue())],
                         [('waiting_for_device', 'not_unlocked_since_boot'), ('device_ready', 'not_unlocked_since_boot')])

    def test_the_wait_keeps_room_to_copy_within_the_step(self):
        devicectl = FakeDevicectl(self.clock, [LOCKED], [failure(LOCKED_TEXT)], seconds=(500, 5))
        self.assertIsInstance(self.copy(devicectl), device_install.NotInstalled)
        # 840 s step budget: the wait ends by 840 - 150 s; the last refused copy takes 5 s.
        self.assertLessEqual(self.clock.now, device_install.INSTALL_BUDGET - device_install.RETRY_ROOM + 5)
        self.assertEqual(notices(self.output.getvalue())[0]['wait_seconds'],
                         device_install.INSTALL_BUDGET - device_install.RETRY_ROOM - 500)

    def test_a_lock_after_an_unreadable_drop_stays_an_unknown_outcome(self):
        # The first copy dropped and the device could not say whether it arrived,
        # so a later wait that runs out cannot claim that nothing was installed.
        devicectl = FakeDevicectl(self.clock, [LOCKED], [failure(TUNNEL), failure(LOCKED_TEXT)])
        with mock.patch('build_manager.apple_devices.device_json', side_effect=devicectl), \
                mock.patch.object(device_install, 'ios_ready'), \
                mock.patch.object(device_install, 'ios_installed', side_effect=RuntimeError('unreadable')):
            with self.assertRaises(RuntimeError) as caught:
                device_install.coredevice_install(UDID, APP, IDENTITY, clock=self.clock, sleep=self.clock.sleep)
        self.assertNotIsInstance(caught.exception, device_install.NotInstalled)
        self.assertRegex(str(caught.exception), 'check whether the app was installed')

    def test_lock_state_is_classified(self):
        for state, expected in ((UNLOCKED, device_install.READY), (LOCKED, device_install.LOCKED_STATE),
                                (JUST_BOOTED, device_install.NOT_UNLOCKED_SINCE_BOOT),
                                (ASLEEP, device_install.UNREACHABLE), (SILENT, device_install.UNREACHABLE)):
            with self.subTest(state=state):
                with mock.patch('build_manager.apple_devices.device_json',
                                side_effect=FakeDevicectl(self.clock, [state])):
                    self.assertEqual(device_install.ios_lock_check(UDID), (expected, 'YAGI-IPAD'))
        with mock.patch('build_manager.apple_devices.device_json', return_value=dict(devices=[])):
            self.assertEqual(device_install.ios_lock_check(UDID), (device_install.UNREACHABLE, UDID))

    def test_no_desktop_notification_popup_or_sound_in_either_mode(self):
        # The Fixture turns any process the install starts into a failure; run both modes through it.
        for wait in (None, '0'):
            with self.subTest(wait=wait):
                if wait is not None:
                    os.environ[WAIT_ENVIRONMENT] = wait
                result = self.copy(FakeDevicectl(Clock(), [LOCKED], [failure(LOCKED_TEXT)]))
                self.assertIsInstance(result, device_install.NotInstalled)
        source = Path(device_install.__file__).read_text(encoding='utf-8')
        for word in ('osascript', 'afplay', 'NSBeep', 'display notification', 'terminal-notifier'):
            self.assertNotIn(word, source)


class NoticeFormatTests(unittest.TestCase):
    def test_notices_round_trip_and_bad_ones_are_refused(self):
        line = notice_line('waiting_for_device', device='YAGI-IPAD', udid=UDID, reason='unreachable',
                           action='Wake and unlock YAGI-IPAD', wait_seconds=600)
        self.assertEqual(parse_device_notice(line + '\n')['reason'], 'unreachable')
        for bad in (dict(reason='sleepy'), dict(action=''), dict(device=''), dict(wait_seconds=-1),
                    dict(wait_seconds=1.5), dict(kind='device_gone'), dict(schema=2)):
            fields = dict(schema=1, kind='waiting_for_device', device='YAGI-IPAD', udid=UDID,
                          reason='unreachable', action='Wake it', wait_seconds=0)
            fields.update(bad)
            with self.subTest(bad=bad):
                self.assertIsNone(parse_device_notice(PREFIX + json.dumps(fields)))
        self.assertIsNone(parse_device_notice('Unlock YAGI-IPAD to continue the install'))
        with self.assertRaises(ValueError):
            notice_line('waiting_for_device', device='YAGI-IPAD', udid=UDID, reason='nope', action='x')

    def test_wait_setting(self):
        self.assertEqual(device_wait({}, 600), 600)  # Manager window runs: the full wait
        self.assertEqual(device_wait({WAIT_ENVIRONMENT: '0'}, 600), 0)
        self.assertEqual(device_wait({WAIT_ENVIRONMENT: '90'}, 600), 90)
        self.assertEqual(device_wait({WAIT_ENVIRONMENT: '99999'}, 600), 3600)
        self.assertEqual(device_wait({WAIT_ENVIRONMENT: 'soon'}, 600), 600)


class StepOutcomeTests(unittest.TestCase):
    """Nothing installed: no attempt record to reconcile, exit 76, and a failed step that may run again."""

    def setUp(self):
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)

    def test_install_removes_its_attempt_record_when_nothing_was_installed(self):
        def refused(device, package, identity, **options):
            yield dict(platform='ios', transport='coredevice', **IDENTITY)
            raise device_install.NotInstalled('YAGI-IPAD stayed locked.')

        with TemporaryDirectory() as folder:
            package, receipt = Path(folder) / 'app.zip', Path(folder) / 'receipt.json'
            package.write_bytes(b'zip')
            with mock.patch.object(device_install, 'ios_install', refused):
                with self.assertRaises(device_install.NotInstalled):
                    device_install.install('ios', UDID, package, receipt)
            self.assertEqual(list(Path(folder).iterdir()), [package])

    def test_a_device_gone_before_the_attempt_is_not_installed_and_named(self):
        devicectl = FakeDevicectl(Clock(), [ASLEEP])
        with TemporaryDirectory() as folder, \
                mock.patch('build_manager.apple_devices.device_json', side_effect=devicectl), \
                mock.patch.object(device_install, 'legacy_ready', return_value=None), \
                mock.patch('build_manager.legacy_ios.tool', return_value='pymobiledevice3'), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as output:
            package = Path(folder) / 'app.zip'
            package.write_bytes(b'zip')
            with self.assertRaisesRegex(device_install.NotInstalled, 'Nothing was installed'):
                device_install.install('ios', UDID, package, Path(folder) / 'receipt.json')
            self.assertEqual(list(Path(folder).iterdir()), [package])
        self.assertEqual([(notice['kind'], notice['device'], notice['reason']) for notice in notices(output.getvalue())],
                         [('device_not_ready', 'YAGI-IPAD', 'unreachable')])
        self.assertEqual(devicectl.lock_reads, 0)

    def test_the_command_exits_with_not_installed_and_passes_its_budget(self):
        argv = ['install', 'ios', '--device', UDID, '--package', 'app.zip', '--receipt', 'r.json', '--budget', '1440']
        with mock.patch.object(device_install, 'install',
                               side_effect=device_install.NotInstalled('YAGI-IPAD stayed locked.')) as install, \
                mock.patch('sys.stderr', new_callable=io.StringIO) as errors:
            self.assertEqual(device_install.command(argv), device_install.NOT_INSTALLED)
        self.assertEqual(install.call_args.kwargs['budget'], 1440)
        self.assertEqual(errors.getvalue(), 'YAGI-IPAD stayed locked.\n')
        with mock.patch.object(device_install, 'install', return_value={}) as install:
            self.assertEqual(device_install.command(argv[:-2]), 0)
        self.assertEqual(install.call_args.kwargs['budget'], device_install.INSTALL_BUDGET)  # older plans

    def plan(self, root, code, codes=(device_install.NOT_INSTALLED,)):
        receipt = str(root / 'receipts' / 'YAGI-IPAD.json')
        install = Phase('install-ios-device-2-YAGI-IPAD', (sys.executable, '-c', code, receipt), str(root),
                        effect='deploy', kind='device', approval_required=False, artifacts=(receipt,),
                        not_performed_exit_codes=codes)
        return Plan('Fixture', 'devices', {}, (install,), str(root / 'workspace'))

    def test_a_not_installed_step_fails_and_runs_again_on_resume(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / 'unlocked'
            code = (f'import pathlib, sys\nif not pathlib.Path({str(marker)!r}).exists():\n'
                    f'    print("YAGI-IPAD stayed locked."); sys.exit({device_install.NOT_INSTALLED})\n'
                    'receipt = pathlib.Path(sys.argv[1]); receipt.parent.mkdir(exist_ok=True)\n'
                    'receipt.write_text("installed")')
            plan = self.plan(root, code)
            first = Executor().run(plan, root / 'result')
            row = first['phases'][0]
            self.assertEqual((first['status'], row['status']), ('failed', 'failed'))
            self.assertTrue(row['retryable'] and row['not_performed'])
            self.assertEqual([phase.id for phase in candidates(plan, first)], [row['id']])  # Retry device install
            marker.write_text('yes')
            second = Executor().run(plan, root / 'result', resume=True)
            self.assertEqual(second['status'], 'passed')

    def test_notices_become_one_event_per_device_and_a_cli_result_entry(self):
        waiting = notice_line('waiting_for_device', device='YAGI-IPAD', udid=UDID, reason='not_unlocked_recently',
                              action='Unlock YAGI-IPAD and keep it awake', wait_seconds=0)
        gave_up = notice_line('device_not_ready', device='YAGI-IPAD', udid=UDID, reason='not_unlocked_recently',
                              action='Unlock YAGI-IPAD and keep it awake')
        code = ('import sys\n'
                'print("Unlock YAGI-IPAD to continue the install: it has been locked too long.")\n'
                f'print({waiting!r}); print({waiting!r}); print({gave_up!r})\n'
                f'sys.exit({device_install.NOT_INSTALLED})')
        events = []
        with TemporaryDirectory() as folder:
            root = Path(folder)
            plan = self.plan(root, code)
            report = Executor(event=events.append).run(plan, root / 'result')
            row = report['phases'][0]
            log = (root / 'result' / row['log']).read_text()
            summary = summarize_run_report(report, root / 'result')
            output = str((root / 'result').resolve())
        waits = [event for event in events if event['type'] == 'waiting_for_device']
        self.assertEqual(waits, [dict(type='waiting_for_device', phase=row['id'], device='YAGI-IPAD', udid=UDID,
                                      reason='not_unlocked_recently', action='Unlock YAGI-IPAD and keep it awake',
                                      wait_seconds=0)])
        self.assertEqual(row['device_notice']['kind'], 'device_not_ready')
        self.assertIn('Unlock YAGI-IPAD to continue the install', log)
        self.assertNotIn(PREFIX, log)
        resume = ['build-manager', 'resume', output, '--confirm', '--expect-identity', plan.identity]
        self.assertEqual(summary['device_actions'], [dict(
            step=row['id'], device='YAGI-IPAD', udid=UDID, reason='not_unlocked_recently',
            action='Unlock YAGI-IPAD and keep it awake', next_actions=[
                dict(id='resume-after-unlock', label='Retry the install now that the device is unlocked', argv=resume),
                dict(id='resume-and-wait', label='Retry the install and wait up to 10 minutes for the unlock',
                     argv=[*resume, '--device-wait', '600']),
                dict(id='install-pending', label='Install the pending build now, as its own run',
                     argv=['build-manager', 'install-pending', '--device', UDID, '--confirm'])])])

    def test_other_exits_of_an_install_stay_unknown(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            result = Executor().run(self.plan(root, 'import sys; sys.exit(1)'), root / 'result')
            self.assertEqual(result['phases'][0]['status'], 'unknown')
            self.assertNotIn('not_performed', result['phases'][0])
            self.assertEqual(summarize_run_report(result, root / 'result')['device_actions'], [])
            result = Executor().run(self.plan(root, 'import sys; sys.exit(76)', codes=()), root / 'other')
            self.assertEqual(result['phases'][0]['status'], 'unknown')

    def test_a_device_retry_says_nothing_was_installed(self):
        import hashlib
        with TemporaryDirectory() as folder:
            root = Path(folder)
            app = root / 'app.zip'
            app.write_bytes(b'prepared app')
            output = root / 'original'
            output.mkdir()
            build = Phase('package', (sys.executable, '-c', 'pass'), str(root), effect='build')
            install = Phase('install-ipad', (sys.executable, '-c', 'pass', str(root / 'r.json')), str(root),
                            effect='deploy', kind='device', approval_required=False, dependencies=('package',),
                            artifacts=(str(root / 'r.json'),), not_performed_exit_codes=(76,))
            plan = Plan('Fixture', 'devices', {}, (build, install), str(root / 'workspace'))
            plan.save(output / 'plan.json')
            (output / 'result.json').write_text(json.dumps(dict(schema=1, status='failed',
                plan_identity=plan.identity, phases=[
                    dict(id='package', status='passed',
                         artifacts=[dict(path=str(app), sha256=hashlib.sha256(app.read_bytes()).hexdigest())]),
                    dict(id='install-ipad', status='failed', exit_code=76, not_performed=True)])))
            retry = prepare(output, 'install-ipad')
            self.assertIn('nothing was installed', retry.settings['warning'])
            self.assertEqual(tuple(retry.phases[-1].not_performed_exit_codes), (76,))

    def test_only_device_installs_may_declare_nothing_was_installed(self):
        with self.assertRaisesRegex(ValueError, 'Only device install steps'):
            Phase('upload', ('true',), '.', effect='upload', provider='firebase', approval_required=False,
                  not_performed_exit_codes=(76,))
        with self.assertRaisesRegex(ValueError, 'Only device install steps'):
            Phase('look', ('true',), '.', effect='inspect', not_performed_exit_codes=(76,))
        # Plans without the field keep their identity.
        phase = Phase('install', ('true',), '.', effect='deploy', kind='device', approval_required=False)
        plan = Plan('Fixture', 'devices', {}, (phase,), '/tmp/workspace')
        self.assertNotIn('not_performed_exit_codes', json.dumps(plan.data()))


class CommandLineTests(unittest.TestCase):
    """The CLI never blocks long on a locked device by default, and reports it as JSON."""

    def setUp(self):
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(WAIT_ENVIRONMENT, None)

    def resume(self, *flags):
        seen = {}
        report = dict(status='failed', plan_identity='a' * 64, phases=[dict(
            id='install-ios-device-2-YAGI-IPAD', status='failed', exit_code=76, not_performed=True, retryable=True,
            device_notice=dict(kind='device_not_ready', device='YAGI-IPAD', udid=UDID, reason='unreachable',
                               action='Wake and unlock YAGI-IPAD', wait_seconds=0))])

        def run_plan(*args, **kwargs):
            seen['wait'] = os.environ.get(WAIT_ENVIRONMENT)
            return report

        with TemporaryDirectory() as folder, mock.patch.object(cli, 'run_plan', side_effect=run_plan), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as output, \
                mock.patch('sys.stderr', new_callable=io.StringIO):
            code = cli.main(['--registry', str(Path(folder) / 'registry'), 'resume', str(Path(folder) / 'run'), *flags])
        return code, json.loads(output.getvalue().splitlines()[-1]), seen

    def test_the_result_names_the_device_and_how_to_continue(self):
        code, result, seen = self.resume()
        self.assertEqual((code, seen['wait']), (1, '0'))  # no wait unless asked
        (entry,) = result['device_actions']
        self.assertEqual({key: entry[key] for key in ('step', 'device', 'udid', 'reason', 'action')},
                         dict(step='install-ios-device-2-YAGI-IPAD', device='YAGI-IPAD', udid=UDID,
                              reason='unreachable', action='Wake and unlock YAGI-IPAD'))
        self.assertEqual(entry['next_actions'][0]['argv'][:4],
                         ['build-manager', 'resume', result['output'], '--confirm'])
        self.assertEqual(entry['next_actions'][1]['argv'][-2:], ['--device-wait', '600'])

    def test_a_wait_can_be_asked_for_and_is_bounded(self):
        self.assertEqual(self.resume('--device-wait', '600')[2]['wait'], '600')
        code, result, _ = self.resume('--device-wait', '4000')
        self.assertNotEqual(code, 0)
        self.assertIn('--device-wait', result['error']['message'])


if __name__ == '__main__':
    unittest.main()
