# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""An unknown device install is settled from the device: passed with proof, else installed again."""
import io
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import Phase, Plan, device_install
from build_manager.continuation_actions import continuation_guidance
from build_manager.reconcilers import reconcilable, reconciler, step_reconciler
from build_manager.workflows import recover_phase_records
from commonUtils.runtime.streams import file_sha256

DEVICE = '00008130-001C30122612001C'
BUNDLE = 'io.example.app'
OLD = 'file:///private/var/containers/Bundle/Application/77BCC61B/App.app/'
NEW = 'file:///private/var/containers/Bundle/Application/0F3A9E21/App.app/'
XPC = ('ERROR: A connection to a remote process could not be established. '
       '(com.apple.dt.CoreDeviceError error 4000 (0xFA0))\n'
       '    NSDebugDescription = A required XPC connection to remoteService was unavailable.\n')


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.package = self.root / 'app.zip'
        self.package.write_bytes(b'package')
        self.receipt = self.root / 'receipts/ios-devices-1-Phone.json'
        self.receipt.parent.mkdir()
        self.attempt = self.receipt.with_name(self.receipt.stem + '.attempt.json')
        self.enterContext(mock.patch('sys.stderr', new_callable=io.StringIO))

    def record_attempt(self, before):
        record = dict(schema=1, device=DEVICE, package=str(self.package), package_sha256=file_sha256(self.package),
                      platform='ios', transport='coredevice', bundleIdentifier=BUNDLE, version='1.0',
                      bundleVersion='202', operation='op-1', status='unknown')
        if before is not None:
            record['before'] = before
        self.attempt.write_text(json.dumps(record))

    def reconcile(self, listed=None, error=None):
        listing = mock.Mock(side_effect=error, return_value=listed)
        with mock.patch.object(device_install, 'ios_installed', listing):
            return device_install.reconcile('ios', DEVICE, self.package, self.receipt, BUNDLE)

    def test_a_new_copy_of_the_app_proves_the_install_and_writes_its_receipt(self):
        self.record_attempt(dict(state='listed', url=OLD))
        result = self.reconcile(dict(bundleIdentifier=BUNDLE, version='1.0', bundleVersion='202', url=NEW))
        self.assertEqual(result['status'], 'passed')
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual((receipt['status'], receipt['reconciled']['url']), ('installed', NEW))
        self.assertFalse(self.attempt.exists())
        self.assertTrue(Path(result['attempt']).is_file())  # The unknown attempt stays as evidence.

    def test_the_same_copy_or_an_unrecorded_one_installs_again(self):
        self.record_attempt(dict(state='listed', url=OLD))
        same = self.reconcile(dict(bundleIdentifier=BUNDLE, version='1.0', bundleVersion='202', url=OLD))
        self.assertEqual(same['status'], 'not-performed')
        self.assertFalse(self.receipt.exists())
        # The retried install no longer refuses: its attempt record was settled.
        self.assertFalse(self.attempt.exists())
        # An attempt from before the folder was recorded: a matching build number proves nothing.
        self.record_attempt(None)
        legacy = self.reconcile(dict(bundleIdentifier=BUNDLE, version='1.0', bundleVersion='202', url=NEW))
        self.assertEqual(legacy['status'], 'not-performed')
        self.assertIn('earlier build', legacy['evidence'])
        self.record_attempt(dict(state='listed', url=OLD))
        unreadable = self.reconcile(error=subprocess.CalledProcessError(1, ['xcrun'], stderr=XPC))
        self.assertEqual(unreadable['status'], 'not-performed')
        self.assertIn('could not list', unreadable['evidence'])

    def test_no_attempt_finished_receipt_or_another_package(self):
        self.assertEqual(self.reconcile()['status'], 'not-performed')
        self.receipt.write_text(json.dumps(dict(status='installed', package_sha256=file_sha256(self.package))))
        self.assertEqual(self.reconcile()['status'], 'passed')
        self.receipt.unlink()
        self.record_attempt(dict(state='absent'))
        self.package.write_bytes(b'rebuilt')
        with self.assertRaisesRegex(ValueError, 'another package'):
            self.reconcile()

    def test_the_read_back_after_an_install_waits_out_an_xpc_drop(self):
        listed = dict(bundleIdentifier=BUNDLE, version='1.0', bundleVersion='202', url=NEW)
        reads = mock.Mock(side_effect=[subprocess.CalledProcessError(1, ['xcrun'], stderr=XPC), listed])
        with mock.patch.object(device_install, 'ios_installed', reads), \
             mock.patch.object(device_install, 'reconnected', return_value=True) as waited:
            self.assertEqual(device_install.verified_listing(DEVICE, BUNDLE, 'coredevice'), listed)
        waited.assert_called_once()
        broken = mock.Mock(side_effect=subprocess.CalledProcessError(1, ['xcrun'], stderr='App is damaged.\n'))
        with mock.patch.object(device_install, 'ios_installed', broken), self.assertRaises(subprocess.CalledProcessError):
            device_install.verified_listing(DEVICE, BUNDLE, 'coredevice')
        self.assertEqual(device_install.before_listing(device_install.before_record(dict(url=OLD))), dict(url=OLD))
        self.assertIsNone(device_install.before_listing(device_install.before_record(None)))
        self.assertIs(device_install.before_listing(None), device_install.UNREAD)


class ReconcilerRouteTests(unittest.TestCase):
    def plan(self, root):
        install = Phase('install-ios-devices-1-Phone', ('python', '-B', '-m', 'build_manager.device_install', 'install',
                        'ios', '--device', DEVICE, '--package', str(root / 'app.zip'), '--receipt',
                        str(root / 'receipt.json'), '--bundle-id', BUNDLE), str(root), effect='deploy',
                        approval_required=False)
        upload = Phase('upload-testflight', ('python', 'upload.py'), str(root), effect='upload', provider='testflight')
        return Plan('Fixture', 'Deliver', {}, (install, upload), str(root / 'workspace'))

    def test_only_manager_device_installs_have_a_reconciler(self):
        with TemporaryDirectory() as folder:
            plan = self.plan(Path(folder))
            self.assertEqual(step_reconciler(plan.phases[0]).device, DEVICE)
            self.assertIsNone(step_reconciler(plan.phases[1]))
            self.assertEqual(reconcilable(plan, ['install-ios-devices-1-Phone', 'upload-testflight']),
                             ['install-ios-devices-1-Phone'])
            with self.assertRaisesRegex(ValueError, 'upload-testflight: the Manager cannot check'):
                reconciler(plan)('upload-testflight', {})

    def test_resume_turns_a_settled_install_into_passed_or_a_retry(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            plan = self.plan(root)
            report = dict(schema=1, plan_identity=plan.identity, status='unknown',
                          phases=[dict(id='install-ios-devices-1-Phone', status='unknown', required=True)])
            for outcome, status in (('passed', 'passed'), ('not-performed', 'interrupted')):
                with mock.patch.object(device_install, 'reconcile', return_value=dict(status=outcome, evidence='x')):
                    rows = recover_phase_records(plan, report, reconcile=reconciler(plan))
                self.assertEqual(rows[0]['status'], status)
                self.assertEqual(rows[0]['receipt']['reconciler'], 'device-install')
            (root / 'run').mkdir()
            plan.save(root / 'run/plan.json')
            guidance = continuation_guidance(report, root / 'run')
            self.assertIn('--reconcile', guidance['next_actions'][-1]['argv'])
            self.assertIn('resume --reconcile', guidance['warning'])


class PlainResumeTests(unittest.TestCase):
    """resume --confirm settles unknown device installs itself, or says what still needs settling."""

    def run_folder(self, root, statuses):
        plan = ReconcilerRouteTests.plan(None, root)
        run = root / 'run'
        run.mkdir()
        plan.save(run / 'plan.json')
        (run / 'result.json').write_text(json.dumps(dict(schema=1, plan_identity=plan.identity, status='unknown',
            phases=[dict(id=step, status=status, required=True) for step, status in statuses.items()])))
        return run

    def args(self, run, **options):
        from types import SimpleNamespace
        return SimpleNamespace(output=run, **dict(dict(reconcile=False, confirm=True), **options))

    def test_only_device_installs_are_settled_without_reconcile(self):
        from build_manager.cli import reconciler_for, unknown_notice
        with TemporaryDirectory() as folder:
            root = Path(folder)
            run = self.run_folder(root, {'install-ios-devices-1-Phone': 'unknown', 'upload-testflight': 'passed'})
            self.assertIsNotNone(reconciler_for(self.args(run)))
            self.assertIsNone(reconciler_for(self.args(run, confirm=False)))  # nothing touches the device unconfirmed
            other = Path(folder) / 'other'
            other.mkdir()
            run = self.run_folder(other, {'install-ios-devices-1-Phone': 'unknown', 'upload-testflight': 'unknown'})
            self.assertIsNone(reconciler_for(self.args(run)))  # an upload can't be checked: nothing is settled
            self.assertIsNotNone(reconciler_for(self.args(run, reconcile=True)))
            notice = unknown_notice(run, dict(phases=[dict(id='install-ios-devices-1-Phone', status='unknown'),
                                                      dict(id='upload-testflight', status='unknown')]))
            self.assertEqual(notice['needs_reconcile'], ['install-ios-devices-1-Phone', 'upload-testflight'])
            self.assertEqual(notice['reconcilable'], ['install-ios-devices-1-Phone'])
            self.assertIn('resume RUN --reconcile --confirm', notice['notice'])
            self.assertIn('Check the others with their provider', notice['notice'])
            self.assertEqual(unknown_notice(run, dict(phases=[dict(id='x', status='passed')])), {})

    def test_a_resume_left_unknown_says_so_and_exits_with_an_error(self):
        from contextlib import redirect_stdout
        from build_manager.cli import main
        with TemporaryDirectory() as folder:
            root = Path(folder)
            run = self.run_folder(root, {'install-ios-devices-1-Phone': 'unknown', 'upload-testflight': 'unknown'})
            report = dict(json.loads((run / 'result.json').read_text()), project='Fixture', operation='Deliver')
            with mock.patch('build_manager.cli.run_plan', return_value=report) as ran, \
                    redirect_stdout(io.StringIO()) as output:
                code = main(['--registry', str(root / 'registry'), 'resume', str(run), '--confirm'])
            record = json.loads(output.getvalue().splitlines()[-1])
        self.assertIsNone(ran.call_args.kwargs['reconcile'])
        self.assertEqual((code, record['status']), (1, 'unknown'))
        self.assertIn('Not retried, because their outcome is unknown', record['notice'])


if __name__ == '__main__':
    unittest.main()
