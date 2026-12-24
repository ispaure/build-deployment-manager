# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

from link_fixtures import directory_link
"""Dedicated machine ownership, recovery and native-readiness boundaries."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from build_manager.profiles import save_json
from build_manager.vm import LinuxVM, WindowsVM
from build_manager.vm_bootstrap import windows_answer


class DedicatedVMTests(unittest.TestCase):
    def test_discovery_checks_owned_bundle_without_power_or_guest_commands(self):
        from build_manager.vm import dedicated_guest
        with self.owned(), patch('build_manager.vm.Parallels', return_value=self.client), patch.object(LinuxVM, 'run', return_value=json.dumps([dict(Home=self.record['bundle'])])) as run:
            self.assertEqual(dedicated_guest('linux', self.folder.name), self.record['uuid'])
            self.assertEqual(run.call_args.args[:3], ('list', self.record['uuid'], '--info'))
            self.client.start.assert_not_called()
            self.client.execute.assert_not_called()
        with patch('build_manager.vm.Parallels', return_value=self.client):
            self.assertEqual(dedicated_guest('windows', self.folder.name), '')

    def setUp(self):
        self.folder = TemporaryDirectory(); self.addCleanup(self.folder.cleanup)
        self.client = Mock(executable='prlctl')
        self.vm = LinuxVM(self.folder.name, self.client)
        self.vm.root.mkdir()
        storage = patch('build_manager.vm.shutil.disk_usage',return_value=Mock(free=64*1024**3))
        storage.start();self.addCleanup(storage.stop)
        self.record = dict(schema=1, name=self.vm.name, uuid='00000000-0000-0000-0000-000000000001',
                           bundle=str(self.vm.root / (self.vm.name + '.pvm')), state='installation-required')

    def owned(self, status='stopped', state='installation-required'):
        self.record['state'] = state
        save_json(self.vm.ownership_receipt_path, self.record)
        Path(self.record['bundle']).mkdir(exist_ok=True)
        self.client.inventory.return_value = [dict(name=self.vm.name, uuid=self.record['uuid'], status=status)]
        return patch.object(self.vm, 'run', return_value=json.dumps([dict(Home=self.record['bundle'])]))

    def test_same_name_without_receipt_is_not_adopted_or_started(self):
        self.client.inventory.return_value = [dict(name=self.vm.name, uuid=self.record['uuid'], status='running')]
        with patch.object(self.vm, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'conflicting'): self.vm.resolve_owned_guest()
            run.assert_not_called()

    def test_matching_uuid_moved_outside_vm_directory_is_rejected(self):
        with self.owned(), patch.object(self.vm, 'run', return_value=json.dumps([dict(Home='/personal/guest.pvm')])):
            with self.assertRaisesRegex(ValueError, 'outside'): self.vm.resolve_owned_guest()

    def test_run_resumes_only_recorded_guest_and_preserves_original_state(self):
        from build_manager.vm import resume_dedicated_guest
        from build_manager.parallels import Parallels
        with self.owned(status='suspended') as run, patch.object(self.vm, 'status', return_value={'state': 'running'}):
            self.vm.power('start')
            run.assert_any_call('resume', self.record['uuid'])
        with self.owned(status='suspended'), patch('build_manager.vm.LinuxVM', return_value=self.vm), patch.object(self.vm, 'power') as power:
            resume_dedicated_guest(dict(uuid=self.record['uuid']), client=self.client, checkout=self.folder.name)
            power.assert_called_once_with('start')
        row = dict(uuid=self.record['uuid'], name=self.vm.name, status='suspended')
        client = Parallels('/fixture/prlctl')
        with patch.object(client, 'selected', return_value=row), patch('build_manager.vm.resume_dedicated_guest') as resume:
            self.assertEqual(client.start(row['uuid'])['status'], 'suspended')
            resume.assert_called_once_with(row, client=client)

    def test_pinned_copy_resumes_the_guest_owned_by_the_checkout_the_manager_names(self):
        from build_manager import vm
        with patch.dict(vm.os.environ, {vm.VM_HOME_ENVIRONMENT: ''}):
            self.assertEqual(vm.vm_home(), Path(vm.__file__).resolve().parents[2])
        with patch.dict(vm.os.environ, {vm.VM_HOME_ENVIRONMENT: self.folder.name}):
            self.assertEqual(vm.vm_home(), Path(self.folder.name).resolve())
            with self.owned(status='suspended'), patch('build_manager.vm.LinuxVM', return_value=self.vm) as linux, \
                    patch.object(self.vm, 'power') as power:
                vm.resume_dedicated_guest(dict(uuid='{' + self.record['uuid'] + '}'), client=self.client)
                power.assert_called_once_with('start')
                self.assertEqual(linux.call_args.args[0], Path(self.folder.name).resolve())

    def test_resume_rejects_unowned_moved_and_busy_guests_without_mutation(self):
        from build_manager.vm import resume_dedicated_guest
        with patch.object(self.vm, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'not an owned'):
                resume_dedicated_guest(dict(uuid=self.record['uuid']), client=self.client, checkout=self.folder.name)
            run.assert_not_called()
        with self.owned(status='suspended'), patch.object(self.vm, 'run', return_value=json.dumps([dict(Home='/personal/guest.pvm')])) as run:
            with self.assertRaisesRegex(ValueError, 'outside'):
                self.vm.power('start')
            self.assertEqual([c.args[0] for c in run.call_args_list], ['list'])
        for state in ('starting', 'stopping', 'pausing', 'paused'):
            with self.subTest(state=state), self.owned(status=state) as run:
                with self.assertRaisesRegex(ValueError, 'busy'):
                    self.vm.power('start')
                self.assertNotIn('resume', [c.args[0] for c in run.call_args_list])

    def test_a_canceled_resume_is_asked_again_and_an_unrestorable_state_is_named(self):
        from build_manager.vm import ParallelsRestoreFailed
        canceled = RuntimeError('Failed to resume the VM: Operation canceled. The operation has been canceled.')
        home = json.dumps([dict(Home=self.record['bundle'])])
        with self.owned(status='suspended') as run, patch('build_manager.vm.time.sleep') as sleep, \
                patch.object(self.vm, 'status', return_value={'state': 'running'}):
            run.side_effect = [home, canceled, None]
            self.vm.power('start')
            sleep.assert_called_once_with(15)
            self.assertEqual([c.args[0] for c in run.call_args_list[1:]], ['resume', 'resume'])
            # A guest that came up while the Manager waited is not asked again.
            run.side_effect = [home, canceled]
            self.client.inventory.side_effect = [
                [dict(name=self.vm.name, uuid=self.record['uuid'], status='suspended')],
                [dict(name=self.vm.name, uuid='{' + self.record['uuid'] + '}', status='running')]]
            self.vm.power('start')
            self.client.inventory.side_effect = None
            # Every attempt canceled: the message points at Parallels and the guest's log.
            run.side_effect = [home, *[canceled] * 4]
            with self.assertRaisesRegex(RuntimeError, 'canceled every request to resume.*waiting dialog'):
                self.vm.power('start')
        log = Path(self.record['bundle']) / 'parallels.log'
        log.write_text('12-19 old line\n')

        def refuse(*args, **kwargs):
            if args[0] == 'list':
                return home
            with log.open('a') as handle:
                handle.write('12-23 06:08:08.597 F /macvm:1/ Restore failed. Reason : Error Domain=VZErrorDomain '
                             'Code=12 "The virtual machine failed to restore with error “invalid argument”." '
                             'UserInfo={}\n12-23 06:08:08.597 F /macvm:1/ Sending question '
                             'PET_QUESTION_MACVM_CANNOT_RESTORE_SUSPEND_STATE\n')
            raise canceled
        with self.owned(status='suspended') as run, patch('build_manager.vm.time.sleep') as sleep:
            run.side_effect = refuse
            with self.assertRaises(ParallelsRestoreFailed) as caught:
                self.vm.power('start')
            sleep.assert_not_called()
        message = str(caught.exception)
        self.assertIn('failed to restore with error “invalid argument”', message)
        self.assertIn('prlctl stop ' + self.record['uuid'] + ' --drop-state', message)
        # Another failure is not retried.
        with self.owned(status='suspended') as run, patch('build_manager.vm.time.sleep') as sleep:
            run.side_effect = [home, RuntimeError('Unable to open the license file')]
            with self.assertRaisesRegex(RuntimeError, 'license'):
                self.vm.power('start')
            sleep.assert_not_called()

    def test_resume_timeout_identifies_only_an_issued_power_request(self):
        from build_manager.parallels import ParallelsStartTimeout
        timeout = subprocess.TimeoutExpired(['prlctl', 'resume', self.record['uuid']], 120)
        with self.owned(status='suspended') as run:
            run.side_effect = [json.dumps([dict(Home=self.record['bundle'])]), timeout]
            with self.assertRaises(ParallelsStartTimeout) as caught:
                self.vm.power('start')
            self.assertEqual(caught.exception.original_state, 'suspended')
            self.assertEqual(caught.exception.uuid, self.record['uuid'])
            run.assert_called_with('resume', self.record['uuid'])
            run.side_effect = timeout
            with self.assertRaises(subprocess.TimeoutExpired) as lookup:
                self.vm.power('start')
            self.assertNotIsInstance(lookup.exception, ParallelsStartTimeout)

    def test_existing_vm_reused_without_resetting_hardware_or_disks(self):
        with self.owned(), patch('build_manager.vm.platform.system', return_value='Darwin'), patch.object(self.vm, 'configure') as configure:
            result = self.vm.ensure()
            self.assertEqual(result['uuid'], self.record['uuid'])
            configure.assert_not_called()

    def test_unregistered_owned_bundle_is_registered_without_creating_a_new_disk(self):
        save_json(self.vm.ownership_receipt_path, self.record); Path(self.record['bundle']).mkdir()
        self.client.inventory.return_value = []
        with patch('build_manager.vm.platform.system', return_value='Darwin'), patch.object(self.vm, 'run') as run, patch.object(self.vm, 'status', return_value={'state':'stopped'}):
            self.vm.ensure()
            run.assert_called_once_with('register', self.record['bundle'])

    def test_partial_configuration_is_recovered_only_while_stopped(self):
        with self.owned(state='creating'), patch('build_manager.vm.platform.system', return_value='Darwin'), patch.object(self.vm, 'configure') as configure:
            self.vm.ensure(); configure.assert_called_once_with(self.record['uuid'])
            self.assertEqual(self.vm.read_ownership_receipt()['state'], 'installation-required')
        with self.owned(status='running', state='creating'), patch('build_manager.vm.platform.system', return_value='Darwin'), patch.object(self.vm, 'configure') as configure:
            with self.assertRaisesRegex(ValueError, 'partially'): self.vm.ensure()
            configure.assert_not_called()

    def test_missing_owned_guest_recreated_with_new_identity_without_accessing_other_guests(self):
        save_json(self.vm.ownership_receipt_path, self.record)
        self.client.inventory.return_value = [dict(name='Held Fedora', uuid='unrelated', status='running')]
        with patch('build_manager.vm.platform.system', return_value='Darwin'), patch.object(self.vm, 'configure'), patch.object(self.vm, 'run') as run, patch.object(self.vm, 'status', return_value={}):
            self.vm.ensure()
            self.assertNotEqual(self.vm.read_ownership_receipt()['uuid'], self.record['uuid'])
            self.assertEqual(run.call_args.args[:2], ('create', self.vm.name))
            self.assertNotIn('unrelated', str(run.call_args))

    def test_media_mismatch_fails_before_hypervisor_mutation(self):
        media = Path(self.folder.name) / 'example.iso'; media.write_bytes(b'incorrect-media')
        with patch.object(self.vm, 'ensure') as ensure:
            with self.assertRaisesRegex(ValueError, 'checksum'): self.vm.initialize(media, '0' * 64)
            ensure.assert_not_called()

    def test_windows_unattended_never_wipes_previously_started_guest(self):
        vm = WindowsVM(self.folder.name, self.client)
        with patch.object(vm, 'ensure'), patch.object(vm, 'resolve_owned_guest', return_value=(dict(ever_started=True),dict(status='stopped'))), patch.object(vm, 'initialize') as initialize:
            with self.assertRaisesRegex(ValueError, 'never-started'): vm.initialize_unattended('fixture.iso','0'*64)
            initialize.assert_not_called()

    def test_readiness_rejects_wrong_os_old_python_and_missing_git(self):
        with self.owned(status='running'):
            for proof in [dict(system='Windows', python_version=[3,14],git='git'),
                          dict(system='Linux', python_version=[3,11],git='git'),
                          dict(system='Linux', python_version=[3,14],git=None)]:
                with patch.object(self.vm,'probe',return_value=proof):
                    with self.assertRaisesRegex(ValueError,'incomplete'): self.vm.readiness()
            self.assertEqual(self.vm.read_ownership_receipt()['state'],'installation-required')

    def test_storage_and_receipt_symlinks_are_rejected(self):
        directory_link(self.vm.ownership_receipt_path, Path(self.folder.name)/'elsewhere')
        with self.assertRaisesRegex(ValueError,'symlink'): self.vm.read_ownership_receipt()

    def test_windows_answer_keeps_security_and_does_not_enable_developer_mode(self):
        import xml.etree.ElementTree as ET
        text=windows_answer('synthetic<&password')
        ET.fromstring(text)
        self.assertIn('synthetic&lt;&amp;password',text)
        self.assertNotIn('ExecutionPolicy',text)
        self.assertNotIn('DeveloperMode',text)
        self.assertNotIn('LabConfig',text)
        self.assertIn('<LogonCount>1</LogonCount>',text)

    def test_corrupt_cached_windows_installer_stops_before_seed_creation(self):
        from build_manager.vm_bootstrap import windows_helpers
        folder=Path(self.folder.name)/'media';folder.mkdir()
        (folder/'python-arm64.exe').write_bytes(b'corrupt installer')
        with patch('build_manager.vm_bootstrap.urllib.request.urlopen') as download:
            with self.assertRaisesRegex(ValueError,'checksum mismatch'): windows_helpers(self.folder.name)
            download.assert_not_called()

    def test_windows_symlink_policy_requires_approval_and_survives_bundle_removal(self):
        vm = WindowsVM(self.folder.name, self.client)
        with patch.object(vm, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'Explicit approval'):
                vm.enable_symlink_testing()
            run.assert_not_called()
        self.assertFalse(vm.symlink_policy())
        record = dict(uuid=self.record['uuid'])
        with patch.object(vm, 'resolve_owned_guest', return_value=(record, dict(status='running'))), patch.object(vm, 'status', return_value={}), patch.object(vm, 'run') as run:
            vm.enable_symlink_testing(approved=True)
            self.assertEqual(run.call_args.args[:3], ('exec', record['uuid'], 'reg.exe'))
            self.assertIn('AllowDevelopmentWithoutDevLicense', run.call_args.args)
        self.assertTrue(WindowsVM(self.folder.name, self.client).symlink_policy())
        from build_manager.vm_bootstrap import windows_bootstrap
        self.assertNotIn('AllowDevelopmentWithoutDevLicense', windows_bootstrap())
        self.assertIn('AllowDevelopmentWithoutDevLicense', windows_bootstrap(developer_mode=vm.symlink_policy()))

    def test_windows_initializer_consumes_persisted_symlink_policy(self):
        vm = WindowsVM(self.folder.name, self.client)
        save_json(vm.root / 'windows-policy.json', dict(schema=1, developer_mode_approved=True))
        record = dict(uuid=self.record['uuid'], media='fixture.iso', media_sha256='0'*64)
        with patch.object(vm, 'ensure'), patch.object(vm, 'resolve_owned_guest', return_value=(record, dict(status='stopped'))), patch.object(vm, 'initialize'), patch.object(vm, 'run'), patch.object(vm, 'status'), patch('build_manager.vm_bootstrap.windows_seed', return_value=Path('seed.iso')) as seed:
            vm.initialize_unattended('fixture.iso', '0'*64)
        seed.assert_called_once_with(vm.root, developer_mode=True)

    def test_low_host_storage_stops_before_creating_a_guest(self):
        self.client.inventory.return_value=[]
        with patch('build_manager.vm.platform.system',return_value='Darwin'),patch('build_manager.vm.shutil.disk_usage',return_value=Mock(free=1024)),patch.object(self.vm,'run') as run:
            with self.assertRaisesRegex(ValueError,'24 GiB'):self.vm.ensure()
            run.assert_not_called()

    def test_guest_control_requires_explicit_approval_and_keeps_individual_sharing_off(self):
        with patch.object(self.vm,'run') as run:
            with self.assertRaisesRegex(ValueError,'Explicit approval'):self.vm.enable_guest_commands()
            run.assert_not_called()
        with self.owned() as run:
            self.vm.enable_guest_commands(approved=True)
            mutations=[call.args for call in run.call_args_list if call.args[0]=='set']
            self.assertEqual(mutations[-1],('set',self.record['uuid'],'--isolate-vm','off'))
            self.assertIn('--shared-clipboard',str(mutations[:-1]))
            self.assertIn('--shf-host',str(mutations[:-1]))

    def test_cached_recreation_recipe_uses_matching_initializer_and_clears_pending_state(self):
        recipe=dict(kind='fedora-cloud',media='/owned/media.qcow2',sha256='0'*64)
        self.record['restore_recipe']=recipe;save_json(self.vm.ownership_receipt_path,self.record)
        with patch.object(self.vm,'_ensure_hardware',return_value={}),patch.object(self.vm,'initialize_cloud',return_value={'state':'first-boot-required'}) as initialize:
            self.vm.ensure()
            initialize.assert_called_once_with(recipe['media'],recipe['sha256'])
            self.assertNotIn('restore_recipe',self.vm.read_ownership_receipt())


class VMUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def test_background_setup_keeps_ui_responsive_and_prevents_worker_destruction(self):
        from threading import Event
        import time
        from build_manager.vm_ui import VMDialog
        entered,release=Event(),Event()
        def ensure():
            entered.set();release.wait(5)
            return dict(name='Synthetic Linux',state='stopped',setup='installation-required',requirements='Test tools',storage='/owned/VM')
        with TemporaryDirectory() as directory:
            (Path(directory)/'src/build_manager').mkdir(parents=True)
            dialog=VMDialog(checkout=directory)
            with patch('build_manager.vm.LinuxVM') as factory:
                factory.return_value.ensure.side_effect=ensure
                dialog.launch('ensure')
                self.assertTrue(entered.wait(2));self.assertFalse(dialog.kind.isEnabled())
                dialog.reject();self.assertTrue(dialog.worker.isRunning())
                release.set()
                deadline=time.monotonic()+3
                while dialog.worker.isRunning() and time.monotonic()<deadline:
                    self.app.processEvents();time.sleep(.01)
                self.app.processEvents()
                self.assertTrue(dialog.kind.isEnabled())
                self.assertIn('Synthetic Linux',dialog.details.text())
                dialog.reject()




class WindowsSignInTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.client = Mock()
        self.vm = WindowsVM(folder.name, self.client)
        self.vm.root.mkdir()
        self.uid = '00000000-0000-0000-0000-000000000001'
        self.record = dict(uuid=self.uid, windows_initialized=True)
        ownership = patch.object(self.vm, 'resolve_owned_guest',
                                 return_value=(self.record, dict(status='running')))
        self.ownership = ownership.start()
        self.addCleanup(ownership.stop)

    def test_session_reuses_existing_console_without_reading_credentials(self):
        with patch('build_manager.windows_signin.wait_for_session', return_value='present'), \
                patch('build_manager.windows_signin.read_login') as read:
            self.vm.ensure_test_session(self.uid)
        read.assert_not_called()

    def test_empty_session_configures_and_restarts_once(self):
        with patch('build_manager.windows_signin.wait_for_session', side_effect=('empty', 'present')), \
                patch('build_manager.windows_signin.session_state', return_value='empty'), \
                patch('build_manager.windows_signin.read_login', return_value='synthetic-password'), \
                patch('build_manager.windows_signin.configure') as configure, \
                patch.object(self.vm, 'run') as run:
            self.vm.ensure_test_session(self.uid)
        configure.assert_called_once_with(self.client, self.uid, 'synthetic-password')
        run.assert_called_once_with('exec', self.uid, 'shutdown.exe', '/r', '/t', '0', timeout=20)

    def test_wrong_guest_and_unknown_session_never_configure_or_reboot(self):
        with patch('build_manager.windows_signin.wait_for_session', return_value='unknown') as wait, \
                patch('build_manager.windows_signin.configure') as configure, \
                patch.object(self.vm, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'Manager-owned'):
                self.vm.ensure_test_session('00000000-0000-0000-0000-000000000002')
            wait.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, 'guest tools'):
                self.vm.ensure_test_session(self.uid)
        configure.assert_not_called()
        run.assert_not_called()

    def test_parallels_reports_active_console_even_when_query_returns_one(self):
        from build_manager.windows_signin import session_state
        rows = ((1, b' bdmtest   console   1   Active   none\r\n', b'', 'present'),
                (1, b'', b'No User exists for *', 'empty'),
                (1, b'Unable to open a session', b'', 'unknown'))
        for code, stdout, stderr, expected in rows:
            with self.subTest(expected=expected), patch('build_manager.windows_signin.subprocess.run',
                    return_value=Mock(returncode=code, stdout=stdout, stderr=stderr)):
                self.assertEqual(session_state(self.client, self.uid), expected)

    def test_setup_configures_the_same_protected_login_before_the_transcript(self):
        from build_manager.vm_bootstrap import windows_bootstrap
        script = windows_bootstrap()
        self.assertLess(script.index('Set-BDMTestSignIn $login.InnerText'), script.index('Start-Transcript'))
        self.assertIn('LsaStorePrivateData', script)
        self.assertNotIn('IgnoreShiftOverride', script)
        self.assertNotIn('AllowDevelopmentWithoutDevLicense', script)


if __name__ == '__main__':
    unittest.main()


class CleanStopTests(unittest.TestCase):
    """A stop asks the guest OS to shut down, waits for it, and never forces the guest off."""

    def setUp(self):
        self.folder = TemporaryDirectory(); self.addCleanup(self.folder.cleanup)
        self.client = Mock(executable='prlctl')
        self.client.command.side_effect = lambda uuid, argv: ['prlctl', 'exec', uuid, *argv]
        self.record = dict(uuid='00000000-0000-0000-0000-000000000002', guest_command_control='explicitly-approved')
        self.states = []
        self.client.inventory.side_effect = lambda: [dict(uuid=self.record['uuid'], name='g',
            status=self.states.pop(0) if len(self.states) > 1 else self.states[0])]
        self.now = [0.0]

    def stop(self, cls=LinuxVM, **run):
        vm = cls(self.folder.name, self.client)
        vm.root.mkdir(exist_ok=True)
        with patch('build_manager.vm.subprocess.run') as process, patch.object(vm, 'run', **run) as prlctl:
            try:
                vm.shut_down(self.record, clock=lambda: self.now[0],
                             sleep=lambda seconds: self.now.__setitem__(0, self.now[0] + seconds))
                outcome = None
            except RuntimeError as error:
                outcome = error
        return outcome, process, prlctl

    def test_linux_and_windows_power_off_from_inside_and_the_stop_waits_for_it(self):
        for cls, command in ((LinuxVM, ['systemctl', 'poweroff']), (WindowsVM, ['shutdown.exe', '/s', '/t', '0'])):
            with self.subTest(guest=cls.kind):
                self.states, self.now = ['running', 'running', 'stopping', 'stopped'], [0.0]
                outcome, process, prlctl = self.stop(cls)
                self.assertIsNone(outcome)
                self.assertEqual(process.call_args.args[0], ['prlctl', 'exec', self.record['uuid'], *command])
                prlctl.assert_not_called()  # no ACPI request, so Parallels never forces it off
                self.assertGreater(self.now[0], 0)  # it waited for the guest to stop

    def test_a_guest_that_does_not_stop_is_reported_and_never_forced(self):
        self.states = ['running']
        outcome, _, prlctl = self.stop()
        self.assertRegex(str(outcome), 'still running 5 minutes after its own OS asked it to shut down. Nothing was forced')
        self.assertFalse(any(call.args[:1] == ('stop',) and '--kill' in call.args for call in prlctl.call_args_list))

    def test_without_guest_commands_acpi_is_the_fallback_and_a_timeout_still_waits(self):
        self.record.pop('guest_command_control')
        self.states = ['running', 'stopped']
        outcome, process, prlctl = self.stop(side_effect=subprocess.TimeoutExpired('prlctl', 300))
        self.assertIsNone(outcome)
        process.assert_not_called()
        self.assertEqual(prlctl.call_args.args, ('stop', self.record['uuid'], '--acpi'))
        self.assertEqual(prlctl.call_args.kwargs['timeout'], LinuxVM.STOP_WAIT)  # longer than Parallels' 120 s

    def test_the_macos_guest_shuts_down_over_ssh_and_falls_back_to_acpi(self):
        from build_manager import mac_guest
        vm = mac_guest.MacOSVM(self.folder.name, self.client)
        data = dict(user='builder', host='10.0.0.2', checkout=vm.checkout)
        with patch.object(mac_guest, 'connection', return_value=data), \
                patch.object(mac_guest, 'ssh', return_value=Mock(returncode=0, stderr='')) as ssh:
            self.assertTrue(vm.request_os_shutdown(self.record))
        self.assertEqual(ssh.call_args.args[1], 'sudo -n /sbin/shutdown -h now')
        with patch.object(mac_guest, 'connection', return_value=data), \
                patch.object(mac_guest, 'ssh', return_value=Mock(returncode=255, stderr='Connection to 10.0.0.2 closed by remote host.')):
            self.assertTrue(vm.request_os_shutdown(self.record))  # the shutdown cut the connection
        with patch.object(mac_guest, 'connection', side_effect=RuntimeError('no address')):
            self.assertFalse(vm.request_os_shutdown(self.record))
        with patch.object(mac_guest, 'connection', return_value=data), \
                patch.object(mac_guest, 'ssh', return_value=Mock(returncode=1, stderr='sudo: a password is required')):
            self.assertFalse(vm.request_os_shutdown(self.record))
