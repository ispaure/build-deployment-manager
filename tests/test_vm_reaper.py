# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Idle passes shut down the Manager's own VMs only when nothing uses them, and only cleanly."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import idle_reaper, vm_reaper

UUID = '00000000-0000-0000-0000-00000000000a'
RULES = dict(idle_reaper.DEFAULTS)


class FakeVM:
    def __init__(self, root, name='Build Deployment Manager (Linux)', status='running', owned=True):
        self.root, self.name, self.status, self.owned, self.stops = Path(root), name, status, owned, 0

    def resolve_owned_guest(self):
        if not self.owned:
            raise ValueError('conflicting guest')
        return dict(uuid=UUID), dict(uuid='{' + UUID + '}', status=self.status)

    def power(self, action):
        assert action == 'stop'
        self.stops += 1
        self.status = 'stopped'


class VMReaperTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.directory = self.root / 'resources'
        environment = mock.patch.dict(os.environ, {idle_reaper.ENVIRONMENT: 'on'})
        environment.start()
        self.addCleanup(environment.stop)
        self.vm = FakeVM(self.root / 'VM')
        self.logged = []
        folder = mock.patch.object(idle_reaper, '_directory', return_value=self.directory)
        folder.start()
        self.addCleanup(folder.stop)

    def reap(self, now, rows=(), dry=False, **rules):
        return vm_reaper.reap(dict(RULES, **rules), dry=dry, now=now, rows=list(rows), vms=dict(linux=self.vm),
                              directory=self.directory, log=self.logged.append, alive=lambda pid: pid == os.getpid())

    def test_an_idle_guest_is_shut_down_after_its_limit_and_logged(self):
        first = self.reap(1000)
        self.assertEqual((first['shutdown'], first['kept'][0]['reason']), ([], 'idle 0 of 30 min'))
        self.assertEqual(self.reap(1000 + 29 * 60)['shutdown'], [])
        result = self.reap(1000 + 31 * 60)
        self.assertEqual(self.vm.stops, 1)
        self.assertRegex(result['shutdown'][0]['reason'], 'nothing used it for 31 min')
        self.assertEqual(self.logged[0]['vm'], self.vm.name)
        self.assertEqual(self.reap(1000 + 40 * 60), dict(shutdown=[], kept=[]))  # stopped: left alone

    def test_a_use_marker_keeps_it_and_the_clock_counts_from_the_end_of_the_last_use(self):
        clock = iter([5000.0, 9000.0])  # the use starts, then ends
        with mock.patch('build_manager.vm.vm_home', return_value=self.root):
            with vm_reaper.in_use('linux', directory=self.directory, now=lambda: next(clock)):
                self.assertEqual(self.reap(1000)['kept'][0]['reason'], 'the Manager is using it')
                self.assertEqual(self.reap(8000)['kept'][0]['reason'], 'the Manager is using it')
        self.assertEqual(list((self.root / 'VM/in-use').iterdir()), [])  # removed when the use ends
        # Used until 9000: 31 minutes later counts from there, not from the first idle pass.
        self.assertEqual(self.reap(9000 + 20 * 60)['shutdown'], [])
        self.assertEqual(len(self.reap(9000 + 31 * 60)['shutdown']), 1)

    def test_a_marker_from_a_process_that_is_gone_does_not_hold_it(self):
        markers = self.root / 'VM/in-use'
        markers.mkdir(parents=True)
        (markers / 'linux.999999.1.json').write_text(json.dumps(dict(pid=999999, kind='linux')))
        self.reap(1000)
        self.assertEqual(len(self.reap(1000 + 31 * 60)['shutdown']), 1)
        self.assertEqual(list(markers.iterdir()), [])

    def test_host_processes_working_with_the_guest_keep_it(self):
        busy = [(5, 'prlctl', f'prlctl exec {UUID} python3 -m pytest')]
        self.assertRegex(self.reap(1000, busy)['kept'][0]['reason'], 'prlctl is using it')
        self.assertEqual(self.reap(1000 + 60 * 60, busy)['shutdown'], [])
        mac = FakeVM(self.root / 'VM', name='Build Deployment Manager (macOS 14)')
        ssh = [(5, 'rsync', 'rsync -a -e ssh -o HostKeyAlias=build-manager-macos src builder@10.0.0.2:x')]
        result = vm_reaper.reap(RULES, now=1000, rows=ssh, vms=dict(macos=mac), directory=self.directory)
        self.assertRegex(result['kept'][0]['reason'], 'rsync is connected to it')
        self.assertEqual(vm_reaper.host_users(dict(uuid=UUID), 'linux', [(1, 'prlctl', f'prlctl stop {UUID} --acpi')]), '')
        backend = [(7, 'python', f'python -m project_build.vm_backend --vm {UUID} --snapshot /tmp/s')]
        self.assertRegex(vm_reaper.host_users(dict(uuid=UUID), 'linux', backend), '^python is using it')

    def test_the_guests_own_parallels_process_is_not_a_use(self):
        app = '/Applications/Parallels Desktop.app/Contents/MacOS/'
        own = [(9, 'prl_vm_app', f'{app}/Parallels VM.app/Contents/MacOS/prl_vm_app --vm-name Build Deployment Manager '
                                 f'(Linux) --uuid {{{UUID}}} --dir-uuid {{c6ea501b-d33e-4f42-83e5-e0da4d9b8ccc}}'),
               (9, 'prl_macvm_app', f'{app}Parallels Mac VM.app/Contents/MacOS/prl_macvm_app --openvm /x/VM/Build '
                                    f'Deployment Manager (macOS 14).macvm --uuid {{{UUID}}}'),
               # The same lines as an older ps parser named them, cut at the first space.
               (9, 'Parallels', f'{app}/Parallels VM.app/Contents/MacOS/prl_vm_app --uuid {{{UUID}}}')]
        self.assertEqual(vm_reaper.host_users(dict(uuid=UUID), 'linux', own), '')
        self.assertEqual(self.reap(1000, own)['kept'][0]['reason'], 'idle 0 of 30 min')
        self.assertEqual(len(self.reap(1000 + 31 * 60, own)['shutdown']), 1)
        stop = [(9, 'prlctl', f'{app}prlctl stop {UUID}')]
        self.assertEqual(vm_reaper.host_users(dict(uuid=UUID), 'linux', stop), '')
        work = [(9, 'prlctl', f'{app}prlctl exec {UUID} python3 /var/tmp/x/.manager-guest.py')]
        self.assertRegex(vm_reaper.host_users(dict(uuid=UUID), 'linux', work), '^prlctl is using it')

    def test_ps_lines_name_programs_kept_in_folders_with_spaces(self):
        from build_manager.idle_reaper import program
        files = {'/Applications/Parallels Desktop.app/Contents/MacOS/prlctl', '/usr/bin/ssh'}
        self.assertEqual(program('/Applications/Parallels Desktop.app/Contents/MacOS/prlctl exec 1 ls',
                                 files.__contains__), 'prlctl')
        self.assertEqual(program('/usr/bin/ssh -o A=b host', files.__contains__), 'ssh')
        self.assertEqual(program('python3 -m tool --vm 1', files.__contains__), 'python3')
        self.assertEqual(program('/gone/Some App/tool run', files.__contains__), 'Some')

    def test_a_guest_started_by_hand_stays_until_the_manager_uses_it(self):
        vm_reaper.started_by_hand('linux', directory=self.directory, now=lambda: 2000.0)
        self.reap(2000)
        self.assertRegex(self.reap(2000 + 600 * 60)['kept'][0]['reason'], 'started by hand')
        with mock.patch('build_manager.vm.vm_home', return_value=self.root):
            with vm_reaper.in_use('linux', directory=self.directory, now=lambda: 50000.0):
                pass
        self.assertEqual(len(self.reap(50000 + 31 * 60)['shutdown']), 1)

    def test_never_list_provisioning_lock_dry_runs_and_unowned_guests(self):
        self.assertEqual(self.reap(1000, never=['linux'])['kept'][0]['reason'], 'on the never-reap list')
        from build_manager.locking import workspace_lock
        self.reap(1000)
        with workspace_lock(self.vm.root / '.provision.lock'):
            self.assertRegex(self.reap(1000 + 60 * 60)['kept'][0]['reason'], 'being set up')
        # The held lock counted as a use at 4600: a dry pass 31 minutes later only says what it would do.
        dry = self.reap(4600 + 31 * 60, dry=True)
        self.assertEqual((len(dry['shutdown']), self.vm.stops), (1, 0))
        self.vm.owned = False
        self.assertEqual(self.reap(4600 + 90 * 60), dict(shutdown=[], kept=[]))

    def test_a_guest_that_will_not_stop_is_reported_not_forced(self):
        def refuse(action):
            raise RuntimeError('still running 5 minutes after its own OS asked it to shut down. Nothing was forced.')
        self.vm.power = refuse
        self.reap(1000)
        result = self.reap(1000 + 31 * 60)
        self.assertRegex(result['shutdown'][0]['error'], 'Nothing was forced')
        self.assertEqual(self.logged[-1]['error'][:13], 'still running')

    def test_the_reaper_settings_take_vm_minutes_and_marking_is_off_in_tests(self):
        self.assertEqual(idle_reaper.validate(dict(vm_minutes=45)), dict(vm_minutes=45))
        with self.assertRaises(ValueError):
            idle_reaper.validate(dict(vm_minutes=0))
        with mock.patch.dict(os.environ, {idle_reaper.ENVIRONMENT: 'off'}), \
                mock.patch('build_manager.vm.vm_home', return_value=self.root):
            with vm_reaper.in_use('linux', directory=self.directory):
                self.assertFalse((self.root / 'VM/in-use').exists())
            vm_reaper.started_by_hand('linux', directory=self.directory)
        self.assertFalse((self.directory / vm_reaper.STATE).exists())


if __name__ == '__main__':
    unittest.main()
