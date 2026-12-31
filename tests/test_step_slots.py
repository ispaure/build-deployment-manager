# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Waits on something outside this Mac hold no slot: step_slots and the executor's handover.

A device install waiting for an unlock, or a TestFlight upload waiting for App Store Connect,
gives back its work-class slot and device lock, isn't counted among its plan's workers, and
never spends its timeout queueing to take them back. The tools here are small Python fixtures
that use step_slots exactly as the Manager's own installer does; the executor is told they are
Manager tools (owns), so no device, Xcode or App Store Connect is ever involved.
"""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest import mock

from build_manager import Executor, Phase, Plan, scheduler, step_slots
from build_manager.profiles import save_profile
from build_manager.resources import HostResourceSlots

DEVICE = 'device:ios:00008027-001511563611002E'


def probe(directory, name, capacity=1):
    """Whether one slot of ``name`` can be taken right now."""
    try:
        with HostResourceSlots(directory).acquire({name: 1}, {name: capacity}, cancelled=Event(), timeout=0):
            return True
    except RuntimeError:
        return False


def tool(code):
    """A fixture step body that imports step_slots like the Manager's tools do."""
    return (sys.executable, '-c', 'from build_manager import step_slots\n' + code)


class ToolTests(unittest.TestCase):
    def test_only_the_managers_own_waiting_tools_take_over_their_slots(self):
        python = sys.executable
        owned = [(python, '-B', '-m', 'build_manager.device_install', 'install', 'ios', '--device', 'X'),
                 (python, '-m', 'build_manager.testflight', 'deliver', '--ipa', 'App.ipa')]
        others = [(python, '-B', '-m', 'build_manager.device_install', 'ready', 'ios', '--device', 'X'),
                  (python, '-m', 'build_manager.firebase', 'distribute'),
                  ('xcrun', 'devicectl', 'device', 'install', 'app'),
                  (python, '-c', 'print("build_manager.device_install install")')]
        for argv in owned:
            self.assertTrue(step_slots.owns(Phase('step', argv, '.')), argv)
        for argv in others:
            self.assertFalse(step_slots.owns(Phase('step', argv, '.')), argv)
        self.assertFalse(step_slots.owns(Phase('cleanup', owned[0], '.', always=True)))

    def test_markers_round_trip_and_ignore_anything_else(self):
        line = step_slots.marker('queued', reason='1 running, 1 allowed now', resource='class:device')
        self.assertEqual(step_slots.parse(line + '\n'), dict(state='queued', reason='1 running, 1 allowed now',
                                                             resource='class:device'))
        for other in ('queued', step_slots.PREFIX + '{"schema": 2, "state": "idle"}',
                      step_slots.PREFIX + '{"schema": 1, "state": "asleep"}', step_slots.PREFIX + 'nonsense'):
            self.assertIsNone(step_slots.parse(other))

    def test_outside_a_step_every_call_does_nothing(self):
        self.assertIsNone(step_slots.start({}))
        self.assertFalse(step_slots.active())
        with step_slots.waiting('nothing to give back') as wait:
            self.assertTrue(wait.retake)
        self.assertLess(abs(step_slots.clock() - time.monotonic()), 1)


class SessionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name) / 'resources'
        scheduler.configure({'device': 1}, self.directory)
        requirements, capacities = scheduler.requirement('device', self.directory)
        requirements[DEVICE], capacities[DEVICE] = 1, 1
        self.spec = step_slots.spec(requirements, capacities, directory=self.directory, project='Fixture',
                                    label='install-ipad')
        self.output = io.StringIO()
        self.addCleanup(step_slots.stop)

    def states(self):
        return [step_slots.parse(line)['state'] for line in self.output.getvalue().splitlines()]

    def test_a_wait_gives_back_the_class_and_the_device_then_takes_them_again(self):
        session = step_slots.start({step_slots.ENVIRONMENT: self.spec}, output=self.output)
        self.assertTrue(step_slots.active())
        self.assertFalse(probe(self.directory, 'class:device'))
        self.assertFalse(probe(self.directory, DEVICE))
        with step_slots.waiting('Waiting for YAGI-IPAD to be unlocked'):
            self.assertTrue(probe(self.directory, 'class:device'))
            self.assertTrue(probe(self.directory, DEVICE))
            self.assertEqual([row['step'] for row in step_slots.idle_steps(self.directory)], ['install-ipad'])
        self.assertFalse(probe(self.directory, 'class:device'))
        self.assertFalse(probe(self.directory, DEVICE))
        self.assertEqual(step_slots.idle_steps(self.directory), [])
        self.assertEqual(self.states(), ['owned', 'working', 'idle', 'working'])
        self.assertIs(step_slots.current(), session)

    def test_a_wait_for_a_dropped_copy_keeps_the_device(self):
        step_slots.start({step_slots.ENVIRONMENT: self.spec}, output=self.output)
        with step_slots.waiting('Waiting for it to come back', keep_device=True):
            self.assertTrue(probe(self.directory, 'class:device'))
            self.assertFalse(probe(self.directory, DEVICE))

    def test_a_wait_that_gave_up_does_not_queue_again(self):
        step_slots.start({step_slots.ENVIRONMENT: self.spec}, output=self.output)
        with step_slots.waiting('Waiting for YAGI-IPAD') as wait:
            wait.retake = False
        self.assertTrue(probe(self.directory, 'class:device'))
        self.assertEqual(self.states(), ['owned', 'working', 'idle'])

    def test_time_queued_for_a_slot_is_not_part_of_the_tools_budget(self):
        session = step_slots.start({step_slots.ENVIRONMENT: self.spec}, output=self.output)
        with ExitStack() as other:
            with step_slots.waiting('away'):
                other.enter_context(HostResourceSlots(self.directory).acquire(
                    {'class:device': 1}, {'class:device': 1}, cancelled=Event(), timeout=0))
                Thread(target=lambda: (time.sleep(.6), other.close()), daemon=True).start()
        self.assertGreaterEqual(session.queued_seconds, .4)
        self.assertGreaterEqual(time.monotonic() - step_slots.clock(), .4)
        self.assertEqual(self.states(), ['owned', 'working', 'idle', 'queued', 'working'])

    def test_the_executor_tracker_pauses_only_while_queued(self):
        now = [0.0]
        released = []
        tracker = step_slots.Tracker(lambda: released.append(True), clock=lambda: now[0])
        for moment, state in ((0, 'owned'), (1, 'owned'), (2, 'idle'), (12, 'queued'), (15, 'working')):
            now[0] = moment
            tracker.update(dict(state=state))
            if state == 'idle':
                self.assertTrue(tracker.idle)
        now[0] = 20
        self.assertEqual(released, [True])
        self.assertEqual(tracker.paused(), 3)
        row = {}
        tracker.record(row)
        self.assertEqual(row, dict(owns_slots=True, slot_wait_seconds=3, idle_seconds=10))


class ExecutorHandoverTests(unittest.TestCase):
    """Real executor runs whose fixture tools take over their slots (owns is patched to say so)."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.resources = self.root / 'resources'
        scheduler.configure({'device': 1, 'io': 1}, self.resources)
        owns = mock.patch('build_manager.step_slots.owns', side_effect=lambda phase: phase.id.startswith('owned-'))
        owns.start()
        self.addCleanup(owns.stop)

    def run_plan(self, *phases, max_workers=1, event=None):
        plan = Plan('Fixture', 'Deliver', {}, phases, str(self.root / 'workspace'), max_workers=max_workers)
        return Executor(resource_directory=self.resources, event=event).run(plan, self.root / 'result')

    def flag(self, name):
        return str(self.root / name)

    def test_a_waiting_install_frees_its_slot_and_worker_for_an_install_on_another_device(self):
        # One device slot and one worker: the second install can only run while the first waits.
        waiting = tool(
            'import pathlib, sys, time\n'
            'step_slots.start()\n'
            'with step_slots.waiting("Waiting for YAGI-IPAD to be unlocked"):\n'
            '    end = time.monotonic() + 20\n'
            f'    while not pathlib.Path({self.flag("other-done")!r}).exists():\n'
            '        if time.monotonic() > end: sys.exit(3)\n'
            '        time.sleep(.05)\n'
            'print("installed after the unlock")\n')
        other = (sys.executable, '-c', f'import pathlib; pathlib.Path({self.flag("other-done")!r}).write_text("ok")')
        events = []
        report = self.run_plan(
            Phase('owned-install-ipad', waiting, str(self.root), timeout=60, work_class='device',
                  resources={DEVICE: 1}),
            Phase('install-iphone', other, str(self.root), timeout=60, work_class='device',
                  resources={'device:ios:other': 1}), event=events.append)
        rows = {row['id']: row for row in report['phases']}
        self.assertEqual(report['status'], 'passed', rows)
        self.assertTrue(rows['owned-install-ipad']['owns_slots'])
        self.assertGreater(rows['owned-install-ipad']['idle_seconds'], 0)
        self.assertNotIn(step_slots.PREFIX, (self.root / 'result' / rows['owned-install-ipad']['log']).read_text())
        self.assertTrue(probe(self.resources, 'class:device'))  # all given back at the end

    def test_queueing_to_take_the_slots_back_never_spends_the_step_timeout(self):
        idle, hold = self.flag('idle'), self.flag('hold')
        code = tool(
            'import pathlib, time\n'
            'step_slots.start()\n'
            'with step_slots.waiting("Waiting for App Store Connect to process the build"):\n'
            f'    pathlib.Path({idle!r}).write_text("idle")\n'
            f'    while not pathlib.Path({hold!r}).exists(): time.sleep(.05)\n'
            'print("distributed")\n')
        stack = ExitStack()

        def hold_slot():
            while not Path(idle).exists():
                time.sleep(.05)
            stack.enter_context(HostResourceSlots(self.resources).acquire(
                {'class:io': 1}, {'class:io': 1}, cancelled=Event(), timeout=10))
            Path(hold).write_text('held')
            time.sleep(3)
            stack.close()
        holder = Thread(target=hold_slot, daemon=True)
        holder.start()
        events = []
        report = self.run_plan(Phase('owned-upload-testflight', code, str(self.root), timeout=2, work_class='io'),
                               event=events.append)
        holder.join(10)
        row = report['phases'][0]
        self.assertEqual((report['status'], row['status']), ('passed', 'passed'), row)
        self.assertGreaterEqual(row['slot_wait_seconds'], 2)
        self.assertTrue(any(event.get('type') == 'waiting' and event.get('phase') == row['id'] for event in events))

    def test_a_step_that_is_not_a_manager_tool_cannot_pause_its_timeout(self):
        line = step_slots.marker('queued', reason='pretend')
        code = (sys.executable, '-c', f'import time; print({line!r}, flush=True); time.sleep(5)')
        report = self.run_plan(Phase('plain-step', code, str(self.root), timeout=1, work_class='io'))
        row = report['phases'][0]
        self.assertEqual(row['status'], 'timeout')
        self.assertIn(step_slots.PREFIX, (self.root / 'result' / row['log']).read_text())

    def test_an_older_tool_that_never_takes_over_keeps_the_executors_slots(self):
        code = (sys.executable, '-c', 'import json, sys; from build_manager import resources, step_slots\n'
                'import os\n'
                'spec = json.loads(os.environ[step_slots.ENVIRONMENT])\n'
                'from threading import Event\n'
                'try:\n'
                '    with resources.HostResourceSlots(spec["directory"]).acquire({"class:io": 1}, {"class:io": 1},'
                ' cancelled=Event(), timeout=0): sys.exit(4)\n'
                'except RuntimeError: print("the executor still holds it")\n')
        report = self.run_plan(Phase('owned-upload-old', code, str(self.root), timeout=30, work_class='io'))
        self.assertEqual(report['status'], 'passed', report['phases'])
        self.assertNotIn('owns_slots', report['phases'][0])

    def test_a_starved_retry_waits_for_the_load_holding_no_slot(self):
        seen = []

        def calm(cancelled, event=lambda message: None, **options):
            seen.append(probe(self.resources, 'class:io'))
            return False
        with mock.patch('build_manager.host_load.starved', return_value=True), \
                mock.patch('build_manager.host_load.wait_for_calm', side_effect=calm):
            report = self.run_plan(Phase('check-load', (sys.executable, '-c', 'import time; time.sleep(5)'),
                                         str(self.root), timeout=.5, effect='inspect', work_class='io'))
        self.assertEqual(report['phases'][0]['status'], 'timeout')
        self.assertEqual(seen, [True])



class ToolWaitTests(unittest.TestCase):
    """The Manager's installer and TestFlight upload give their slots back for each wait."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name) / 'resources'
        scheduler.configure({'device': 1, 'io': 1}, self.directory)
        self.addCleanup(step_slots.stop)

    def start(self, work_class, *extra):
        requirements, capacities = scheduler.requirement(work_class, self.directory)
        for name in extra:
            requirements[name], capacities[name] = 1, 1
        return step_slots.start({step_slots.ENVIRONMENT: step_slots.spec(
            requirements, capacities, directory=self.directory, label='step')}, output=io.StringIO())

    def held(self):
        return probe(self.directory, 'class:device') is False, probe(self.directory, DEVICE) is False

    def test_an_unlock_wait_gives_back_the_device_and_reads_the_app_again_after(self):
        from build_manager import device_install
        import subprocess
        self.start('device', DEVICE)
        locked = subprocess.CalledProcessError(1, ['xcrun', 'devicectl'], stderr=(
            'The device has not been unlocked recently (com.apple.dt.RemotePairingError error 1016 (0x3F8))'))
        outcomes, during = [locked, {}], []

        def devicectl(arguments, **options):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            during.append(('copy', self.held()))
            return outcome

        def unlock(device, limit, state, name, **options):
            during.append(('wait', self.held()))
            return device_install.READY, name
        refresh = mock.Mock(return_value=dict(url='file:///after/'))
        with mock.patch('build_manager.apple_devices.device_json', side_effect=devicectl), \
                mock.patch.object(device_install, 'ios_lock_check', return_value=(device_install.LOCKED_STATE, 'iPad')), \
                mock.patch.object(device_install, 'wait_for_unlock', side_effect=unlock), \
                mock.patch('sys.stdout', new_callable=io.StringIO):
            copies = device_install.coredevice_install('X', Path('/prepared/App.app'), {}, None,
                                                       notices=device_install.Notices(), refresh=refresh)
        self.assertEqual(copies, 2)
        self.assertEqual(during, [('wait', (False, False)), ('copy', (True, True))])
        refresh.assert_called_once()

    def test_a_dropped_copy_keeps_the_device_while_it_comes_back(self):
        from build_manager import device_install
        import subprocess
        self.start('device', DEVICE)
        dropped = subprocess.CalledProcessError(1, ['xcrun', 'devicectl'], stderr='tunnel connection failed')
        outcomes, during = [dropped, {}], []

        def devicectl(arguments, **options):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        def back(*arguments, **options):
            during.append(self.held())
            return True
        with mock.patch('build_manager.apple_devices.device_json', side_effect=devicectl), \
                mock.patch.object(device_install, 'reconnected', side_effect=back), \
                mock.patch.object(device_install, 'ios_installed', return_value=None), \
                mock.patch('sys.stderr', new_callable=io.StringIO):
            copies = device_install.coredevice_install('X', Path('/prepared/App.app'), {'bundleIdentifier': 'a.b'})
        self.assertEqual(copies, 2)
        self.assertEqual(during, [(False, True)])  # the class slot given back, the device kept

    def test_testflight_holds_no_slot_while_apple_processes_the_build(self):
        from build_manager import testflight
        self.start('io')
        seen = {}

        def processed(*arguments, **options):
            seen['processing'] = probe(self.directory, 'class:io')
            return dict(id='build-1')

        def upload(*arguments):
            seen['upload'] = probe(self.directory, 'class:io')
        with TemporaryDirectory() as folder:
            receipt = Path(folder) / 'receipt.json'
            auth = Path(folder) / 'auth.json'
            auth.write_text('{}')
            args = mock.Mock(receipt=receipt, ipa=Path(folder) / 'App.ipa', bundle_id='a.b', auth=str(auth),
                             app_id='1', group_id='g', internal_group='', external_group='', notes_file=None,
                             wait_minutes=1)
            api = mock.Mock()
            api.request.return_value = {'data': {'attributes': {'bundleId': 'a.b'}}}
            with mock.patch.object(testflight, 'ipa_identity', return_value=dict(bundle_id='a.b', version='1', build='2')), \
                    mock.patch.object(testflight, 'AppStoreConnectClient', return_value=api), \
                    mock.patch.object(testflight, 'tester_groups', return_value=({'id': 'g', 'attributes': {'name': 'G'}},)), \
                    mock.patch.object(testflight, 'builds', return_value=[]), \
                    mock.patch.object(testflight, 'upload', side_effect=upload), \
                    mock.patch.object(testflight, 'wait_for_processed_build', side_effect=processed), \
                    mock.patch.object(testflight, 'distribute', return_value=dict(external_state='IN_BETA_TESTING')), \
                    mock.patch('sys.stdout', new_callable=io.StringIO):
                testflight.deliver(args)
            self.assertEqual(json.loads(receipt.read_text())['status'], 'delivered')
        self.assertEqual(seen, dict(upload=False, processing=True))


class OverviewTests(unittest.TestCase):
    def test_the_queue_lists_steps_waiting_outside_the_mac(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder) / 'resources'
            allowed = {'project', 'step', 'reason', 'since', 'pid'}
            save_profile(directory / step_slots.IDLE_FOLDER / 'live.json', dict(
                project='Fixture', step='upload-testflight', reason='Waiting for App Store Connect',
                since=time.time() - 30, pid=os.getpid()), allowed=allowed)
            gone = directory / step_slots.IDLE_FOLDER / 'gone.json'
            save_profile(gone, dict(project='Old', step='install', reason='x', since=time.time(),
                                    pid=2 ** 22 + 12345), allowed=allowed)
            view = scheduler.overview(directory, devices=False)
        self.assertEqual([(row['project'], row['step']) for row in view['idle_steps']],
                         [('Fixture', 'upload-testflight')])
        self.assertGreaterEqual(view['idle_steps'][0]['waited_seconds'], 29)
        self.assertFalse(gone.exists())  # its process is gone
        device = next(row for row in view['classes'] if row['name'] == 'device')
        self.assertEqual(device['running'], [])  # an idle step holds no slot


if __name__ == '__main__':
    unittest.main()
