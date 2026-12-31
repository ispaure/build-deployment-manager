# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A device that was locked or away leaves its install pending, not a failed build.

Runs are real executor runs of harmless fixture steps: a ``ready`` step that exits as the
Manager's installer does for an unreachable device (75), and installs that exit NOT_INSTALLED
(76). ``--device`` in their argv is only a label; no device, devicectl or adb is touched, and
installing a pending build is checked with a stand-in for the run it would start.
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import Executor, Phase, Plan, pending_installs
from build_manager.api import summarize_run_report
from build_manager.device_notice import notice_line
from build_manager.device_retry import candidates
from build_manager.history import progress
from build_manager.run_activity import describe

IPAD, IPHONE = '00008027-001511563611002E', '00008130-001C30122612001C'
PYTHON = sys.executable
# An install that went through: it writes the receipt its step declares.
INSTALLED = ('import pathlib, sys; receipt = pathlib.Path(sys.argv[sys.argv.index("--receipt") + 1]); '
             'receipt.parent.mkdir(parents=True, exist_ok=True); receipt.write_text("{}")')


def away(device, name):
    """What the Manager's installer prints and exits with when a device stayed away."""
    line = notice_line('device_not_ready', device=name, udid=device, reason='unreachable',
                       action='Wake and unlock ' + name + ', and keep it on the same Wi-Fi network as this Mac')
    return f'import sys; print({line!r}); sys.exit(76)'


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.package = self.root / 'artifacts' / 'App.ipa'
        self.back = self.root / 'devices-back'  # once it exists, every device is reachable

    def phases(self, *, ready_exit=75, install_code=None, check='pass', opening=False):
        package = Phase('package', (PYTHON, '-c', f'import pathlib; p = pathlib.Path({str(self.package)!r}); '
                                    'p.parent.mkdir(exist_ok=True); p.write_bytes(b"signed app")'),
                        str(self.root), effect='build', kind='build', artifacts=(str(self.package),))
        test = Phase('unit-tests', (PYTHON, '-c', check), str(self.root), effect='test')
        rows = [package, test]
        back = str(self.back)
        for index, (device, name, ready, code) in enumerate((
                (IPAD, 'YAGI-IPAD', ready_exit, INSTALLED),
                (IPHONE, 'iPhone 15 Pro Max', 0, install_code or (
                    f'import pathlib, sys\nif pathlib.Path({back!r}).exists():\n    {INSTALLED}\n    sys.exit(0)\n'
                    + away(IPHONE, 'iPhone 15 Pro Max')))), 1):
            receipt = str(self.root / 'receipts' / f'{index}.json')
            connect = Phase(f'ready-{index}', (PYTHON, '-c', 'import pathlib, sys; '
                                               f'sys.exit(0 if pathlib.Path({back!r}).exists() else {ready})',
                                               '--device', device),
                            str(self.root), effect='inspect', kind='connection', dependencies=('package',),
                            label='Connect to ' + name)
            install = Phase(f'install-{index}', (PYTHON, '-c', code, '--device', device, '--package', str(self.package),
                                                 '--receipt', receipt, *(('--open',) if opening else ())),
                            str(self.root), effect='deploy', kind='device', approval_required=False,
                            dependencies=('package', 'unit-tests', connect.id), artifacts=(receipt,),
                            not_performed_exit_codes=(76,), resources={f'device:ios:{device}': 1},
                            label='Install on ' + name)
            rows += [connect, install]
        return tuple(rows)

    def run_plan(self, name='result', **options):
        plan = Plan('Fixture', 'Build and install', {}, self.phases(**options), str(self.root / 'workspace'),
                    effect='deploy', max_workers=4)
        output = self.root / name
        return plan, output, Executor(resource_directory=self.root / 'resources').run(plan, output, confirmed=True)


class RunOutcomeTests(Fixture):
    def test_a_passed_build_with_absent_devices_ends_with_its_installs_pending(self):
        plan, output, report = self.run_plan()
        self.assertEqual(report['status'], 'failed')  # unchanged: exit codes and older readers keep working
        self.assertEqual(report['outcome'], 'install_pending')
        self.assertEqual([(row['step'], row['device'], row['label'], row['reason'], row['blocked_by'])
                          for row in report['pending_installs']],
                         [('install-1', IPAD, 'YAGI-IPAD', 'unreachable', ['ready-1']),
                          ('install-2', IPHONE, 'iPhone 15 Pro Max', 'unreachable', [])])
        summary = summarize_run_report(report, output)
        self.assertEqual(summary['outcome'], 'install_pending')
        self.assertEqual(summary['status'], 'failed')
        self.assertEqual(summary['pending_installs'][0]['next_actions'][0]['argv'],
                         ['build-manager', 'install-pending', '--device', IPAD, '--confirm'])
        self.assertIn('--watch', summary['pending_installs'][1]['next_actions'][1]['argv'])
        text, detail = describe(dict(status='failed', **progress(report, output)))
        # Completed*: the build passed, two devices still need their install (delivery_steps.display).
        self.assertEqual(text, 'Completed* · install pending · YAGI-IPAD, iPhone 15 Pro…')
        self.assertIn('The build passed. Not installed on YAGI-IPAD (unreachable), iPhone 15 Pro Max (unreachable); '
                      'install pending.', detail)
        self.assertEqual((summary['build_passed'], summary['display_status']), (True, 'passed_partial'))

    def test_a_failed_check_is_still_a_plain_failure(self):
        _, output, report = self.run_plan(check='raise SystemExit(1)')
        self.assertEqual(report['status'], 'failed')
        self.assertNotIn('outcome', report)
        self.assertNotIn('pending_installs', report)
        self.assertEqual(summarize_run_report(report, output)['pending_installs'], [])
        self.assertTrue(describe(dict(status='failed', **progress(report, output)))[0].startswith('Failed'))

    def test_a_connection_that_failed_for_another_reason_is_not_pending(self):
        _, _, report = self.run_plan(ready_exit=1)
        self.assertEqual([row['step'] for row in report['pending_installs']], ['install-2'])
        self.assertNotIn('outcome', report)  # ready-1 failed for a reason a later install won't fix

    def test_another_install_failure_keeps_the_run_failed(self):
        _, _, report = self.run_plan(install_code='import sys; sys.exit(1)')
        self.assertEqual(report['phases'][-1]['status'], 'unknown')
        self.assertNotIn('outcome', report)

    def test_runs_saved_before_this_are_read_from_their_plan(self):
        plan, output, report = self.run_plan()
        older = {key: value for key, value in report.items() if key not in {'pending_installs', 'outcome'}}
        summary = summarize_run_report(older, output)
        self.assertEqual(summary['outcome'], 'install_pending')
        self.assertEqual([row['step'] for row in summary['pending_installs']], ['install-1', 'install-2'])

    def test_resuming_once_the_devices_are_back_clears_them(self):
        plan, output, report = self.run_plan()
        self.assertEqual(len(report['pending_installs']), 2)
        self.back.write_text('awake')
        resumed = Executor(resource_directory=self.root / 'resources').run(plan, output, confirmed=True, resume=True)
        self.assertEqual(resumed['status'], 'passed')
        self.assertNotIn('pending_installs', resumed)
        self.assertNotIn('outcome', resumed)


class ManagerInstallerTests(Fixture):
    def test_the_managers_installer_exiting_not_installed_proves_nothing_was_installed(self):
        # A plan that never declared not_performed_exit_codes, like a project adapter's own.
        fake = self.root / 'fake'
        (fake / 'build_manager').mkdir(parents=True)
        (fake / 'build_manager' / '__init__.py').write_text('')
        (fake / 'build_manager' / 'device_install.py').write_text(away(IPAD, 'YAGI-IPAD'))
        receipt = str(self.root / 'r.json')
        install = Phase('install-ipad', (PYTHON, '-B', '-m', 'build_manager.device_install', 'install', 'ios',
                                         '--device', IPAD, '--package', 'App.ipa', '--receipt', receipt),
                        str(self.root), effect='deploy', kind='device', approval_required=False, artifacts=(receipt,),
                        environment=dict(PYTHONPATH=str(fake)), resources={f'device:ios:{IPAD}': 1})
        plan = Plan('Fixture', 'Install', {}, (install,), str(self.root / 'workspace'), effect='deploy')
        report = Executor(resource_directory=self.root / 'resources').run(plan, self.root / 'run', confirmed=True)
        row = report['phases'][0]
        self.assertEqual((row['status'], row['not_performed'], row['retryable']), ('failed', True, True))
        self.assertEqual(report['outcome'], 'install_pending')
        self.assertEqual(report['pending_installs'][0]['platform'], 'ios')
        self.assertTrue(pending_installs.proves_nothing_installed(install, dict(exit_code=76)))
        self.assertFalse(pending_installs.proves_nothing_installed(install, dict(exit_code=1)))
        other = Phase('install-x', (PYTHON, '-c', 'pass'), '.', effect='deploy', kind='device', approval_required=False)
        self.assertFalse(pending_installs.proves_nothing_installed(other, dict(exit_code=76)))

    def test_a_run_saved_with_that_exit_as_unknown_is_pending_too(self):
        plan = dict(effect='deploy', phases=[dict(id='install-ipad', effect='deploy', kind='device', argv=[
            PYTHON, '-m', 'build_manager.device_install', 'install', 'ios', '--device', IPAD])])
        rows = [dict(id='install-ipad', status='unknown', exit_code=76, required=True)]
        self.assertEqual([row['step'] for row in pending_installs.run_pending(plan, rows)], ['install-ipad'])
        self.assertEqual(pending_installs.outcome(plan, rows, 'unknown'), '')
        rows[0]['exit_code'] = 1
        self.assertEqual(pending_installs.run_pending(plan, rows), [])


class RetryTests(Fixture):
    def test_an_install_its_connection_found_away_can_be_retried(self):
        plan, output, report = self.run_plan()
        self.assertEqual({phase.id for phase in candidates(plan, report)}, {'install-1', 'install-2'})
        _, _, report = self.run_plan(name='other', ready_exit=1)
        self.assertEqual({phase.id for phase in candidates(plan, report)}, {'install-2'})

    def test_installing_a_pending_build_retries_exactly_that_step_and_never_opens_the_app(self):
        plan, output, report = self.run_plan(opening=True)
        entry = dict(report['pending_installs'][0], run=str(output), project='Fixture', project_key='fixture')
        retry = pending_installs.retry_plan(entry)
        self.assertEqual(retry.operation, 'Install pending build')
        self.assertEqual([phase.id for phase in retry.phases], ['verify-original-inputs', 'install-1'])
        install = retry.phases[1]
        self.assertNotIn('--open', install.argv)
        self.assertIn(str(self.package), install.argv)
        self.assertFalse(install.approval_required)
        self.assertEqual(retry.settings['original_step'], 'install-1')

        started = []

        def run(plan, output, **options):
            started.append((plan.operation, options['confirmed']))
            return dict(status='passed', phases=[])
        bridge = mock.Mock(root=self.root, checked_results_directory=lambda: self.root / 'results')
        with mock.patch('build_manager.bridge.ProjectBridge', return_value=bridge), \
                mock.patch('build_manager.test_storage.prepare_writer', return_value=self.root / 'results'):
            results = pending_installs.install(object(), [entry], run=run)
        self.assertEqual(started, [('Install pending build', True)])
        self.assertEqual((results[0]['status'], results[0]['device']), ('installed', IPAD))
        self.assertTrue(results[0]['retry_run'].startswith(str(self.root / 'results')))

    def test_a_device_still_away_stays_pending(self):
        plan, output, report = self.run_plan()
        entry = dict(report['pending_installs'][1], run=str(output), project='Fixture', project_key='fixture')
        bridge = mock.Mock(root=self.root, checked_results_directory=lambda: self.root / 'results')
        still = dict(status='failed', outcome='install_pending', phases=[dict(
            id='install-2', status='failed', not_performed=True, device_notice=dict(action='Wake it'))])
        with mock.patch('build_manager.bridge.ProjectBridge', return_value=bridge), \
                mock.patch('build_manager.test_storage.prepare_writer', return_value=self.root / 'results'):
            results = pending_installs.install(object(), [entry], run=lambda *a, **k: still)
        self.assertEqual((results[0]['status'], results[0]['detail']), ('pending', 'Wake it'))


class Registry:
    def read(self):
        return dict(projects=dict(fixture=dict(name='Fixture')))


class FindTests(Fixture):
    def find(self, rows, **options):
        with mock.patch('build_manager.bridge.ProjectBridge'), \
                mock.patch('build_manager.test_storage.run_listing', return_value=(self.root, [], ())), \
                mock.patch('build_manager.history.recent_runs', return_value=rows):
            return pending_installs.find(Registry(), **options)

    def row(self, output, report, hours_ago=1):
        started = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
        return dict(path=str(output / 'result.json'), status=report['status'], started_at=started)

    def test_the_newest_delivery_to_each_device_decides(self):
        _, pending_output, pending = self.run_plan(name='older')
        _, newer_output, newer = self.run_plan(name='newer', ready_exit=0, install_code=INSTALLED)
        self.assertEqual(newer['status'], 'passed')
        rows = [self.row(newer_output, newer), self.row(pending_output, pending, hours_ago=2)]
        self.assertEqual(self.find(rows), [])  # both devices got the newer build
        found = self.find(list(reversed(rows)))
        self.assertEqual({(row['step'], row['device']) for row in found}, {('install-1', IPAD), ('install-2', IPHONE)})
        self.assertEqual({row['run'] for row in found}, {str(pending_output)})
        self.assertEqual([row['device'] for row in self.find(list(reversed(rows)), device=IPHONE)], [IPHONE])

    def test_a_newer_run_that_never_reached_the_device_does_not_supersede(self):
        _, pending_output, pending = self.run_plan(name='older')
        _, failed_output, failed = self.run_plan(name='newer', check='raise SystemExit(1)')
        rows = [self.row(failed_output, failed), self.row(pending_output, pending, hours_ago=2)]
        self.assertEqual(len(self.find(rows)), 2)

    def test_old_runs_are_left_alone(self):
        _, output, report = self.run_plan()
        self.assertEqual(self.find([self.row(output, report, hours_ago=100)]), [])
        self.assertEqual(len(self.find([self.row(output, report, hours_ago=100)], hours=200)), 2)


class FinishTests(unittest.TestCase):
    def entry(self, device):
        return dict(project='Fixture', project_key='fixture', run='/runs/a', step='install-' + device, device=device,
                    label=device, reason='unreachable', action='Wake it')

    def test_without_watch_every_pending_install_is_tried_once(self):
        entries = [self.entry('a'), self.entry('b')]
        with mock.patch.object(pending_installs, 'find', side_effect=[entries, [entries[1]]]), \
                mock.patch.object(pending_installs, 'install', return_value=[
                    dict(status='installed'), dict(status='pending')]) as install:
            result = pending_installs.finish(Registry())
        self.assertEqual(install.call_args.args[1], entries)
        self.assertEqual(result['status'], 'pending')
        self.assertEqual([row['device'] for row in result['pending']], ['b'])

    def test_watch_installs_each_build_once_its_device_is_back(self):
        entries = [self.entry('a')]
        reachable = iter([False, True])
        with mock.patch.object(pending_installs, 'find', side_effect=[entries, entries, entries, [], []]), \
                mock.patch.object(pending_installs, 'install', side_effect=lambda registry, chosen, **options: [
                    dict(status='installed') for _ in chosen]) as install:
            result = pending_installs.finish(Registry(), watch=True, poll_seconds=.01,
                                             ready=lambda entry: next(reachable))
        self.assertEqual([call.args[1] for call in install.call_args_list], [[], entries])
        self.assertEqual((result['status'], result['pending']), ('passed', []))

    def test_watch_stops_when_cancelled(self):
        from threading import Event
        cancelled = Event()
        cancelled.set()
        with mock.patch.object(pending_installs, 'find', return_value=[self.entry('a')]), \
                mock.patch.object(pending_installs, 'install', return_value=[]):
            result = pending_installs.finish(Registry(), watch=True, cancelled=cancelled, ready=lambda entry: False)
        self.assertEqual(result['status'], 'cancelled')


class CommandTests(unittest.TestCase):
    def test_watch_needs_confirmation(self):
        from io import StringIO
        from contextlib import redirect_stdout
        from build_manager.cli import main
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()) as output:
            code = main(['--registry', folder, 'install-pending', '--watch'])
        self.assertEqual(code, 2)
        self.assertIn('--watch installs', json.loads(output.getvalue().splitlines()[-1])['error']['message'])

    def test_without_confirmation_it_only_lists(self):
        from io import StringIO
        from contextlib import redirect_stdout
        from build_manager.cli import main
        found = [dict(project='Fixture', run='/runs/a', started_at='', step='install-1', device=IPAD,
                      label='YAGI-IPAD', reason='unreachable', action='Wake it', project_key='fixture')]
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()) as output, \
                mock.patch.object(pending_installs, 'find', return_value=found), \
                mock.patch.object(pending_installs, 'install') as install:
            code = main(['--registry', folder, 'install-pending', '--device', IPAD])
        install.assert_not_called()
        record = json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual((code, record['installed'], record['pending'][0]['device']), (0, None, IPAD))


if __name__ == '__main__':
    unittest.main()
