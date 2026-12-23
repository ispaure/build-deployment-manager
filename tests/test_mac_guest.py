# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The macOS build machine without a guest: ownership, recreation, setup steps, address, builds."""
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import mac_guest

UUID = '8bdcfbc2-1e27-4252-b960-41f746ca4d99'


class FakeParallels:
    executable = 'prlctl'

    def __init__(self, rows=()):
        self.rows = list(rows)

    def inventory(self):
        return self.rows


def receipt(checkout, **values):
    root = Path(checkout).resolve() / 'VM'
    root.mkdir(exist_ok=True)
    data = dict(dict(schema=1, uuid=UUID, name=mac_guest.GUEST_NAME, bundle=str(root / (mac_guest.GUEST_NAME + '.macvm')),
                     state='ready'), **values)
    (root / 'macos.json').write_text(json.dumps(data))
    return data


class OwnershipTests(unittest.TestCase):
    def test_without_a_receipt_the_guest_is_created_by_setup(self):
        with TemporaryDirectory() as checkout:
            with self.assertRaisesRegex(ValueError, 'mac_guest setup'):
                mac_guest.owned_receipt(checkout)

    def test_a_receipt_for_a_bundle_elsewhere_is_refused(self):
        with TemporaryDirectory() as checkout:
            receipt(checkout)
            data = json.loads((Path(checkout) / 'VM' / 'macos.json').read_text())
            data['bundle'] = '/elsewhere/guest.macvm'
            (Path(checkout) / 'VM' / 'macos.json').write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                mac_guest.owned_receipt(checkout)

    def test_a_same_named_guest_without_this_receipt_is_never_adopted(self):
        with TemporaryDirectory() as checkout:
            vm = mac_guest.MacOSVM(checkout, FakeParallels([dict(name=mac_guest.GUEST_NAME, uuid='{' + UUID + '}',
                                                                  status='running')]))
            with mock.patch.object(mac_guest.sys, 'platform', 'darwin'), self.assertRaisesRegex(ValueError, 'conflicting'):
                vm.ensure()


class RecreationTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def guest(self, checkout):
        vm = mac_guest.MacOSVM(checkout, FakeParallels())
        vm.run = lambda *args, **_: self.calls.append([str(a) for a in args]) or ''
        return vm

    def test_a_lost_guest_is_recreated_from_its_verified_restore_image_and_needs_setup_again(self):
        with TemporaryDirectory() as checkout, mock.patch.object(mac_guest.sys, 'platform', 'darwin'), \
                mock.patch.object(mac_guest.shutil, 'disk_usage', return_value=mock.Mock(free=10**12)):
            image = Path(checkout) / 'restore.ipsw'
            image.write_bytes(b'image')
            digest = hashlib.sha256(b'image').hexdigest()
            receipt(checkout, user='builder', host='10.0.0.2', xcode='/Applications/Xcode_15.4.app',
                    xcode_media=dict(media='/m/Xcode.xip', sha256='0' * 64),
                    recipe=dict(kind='macos-ipsw', media=str(image), sha256=digest))
            status = self.guest(checkout).ensure()
            create = next(c for c in self.calls if c[0] == 'create')
            self.assertEqual(create[:5], ['create', mac_guest.GUEST_NAME, '-o', 'macos', '--restore-image'])
            self.assertEqual(create[5], str(image))
            record = json.loads((Path(checkout) / 'VM' / 'macos.json').read_text())
            self.assertEqual(create[create.index('--uuid') + 1], record['uuid'])
            self.assertNotEqual(record['uuid'], UUID)
            self.assertEqual(record['state'], 'setup-assistant-required')
            self.assertNotIn('user', record)  # the new guest has no account yet
            self.assertEqual(record['xcode_media']['media'], '/m/Xcode.xip')  # what reinstalls Xcode is kept
            self.assertTrue((Path(checkout) / 'VM' / 'macos.previous.json').exists())
            self.assertIn(['set', record['uuid'], '--cpus', '8', '--memsize', '16384'], self.calls)
            self.assertEqual(status['setup'], 'setup-assistant-required')

    def test_a_restore_image_with_another_checksum_creates_nothing(self):
        with TemporaryDirectory() as checkout, mock.patch.object(mac_guest.sys, 'platform', 'darwin'):
            image = Path(checkout) / 'restore.ipsw'
            image.write_bytes(b'tampered')
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                self.guest(checkout).ensure(image, '0' * 64)
            self.assertFalse(any(c[0] == 'create' for c in self.calls))


class SetupTests(unittest.TestCase):
    def test_before_the_account_exists_setup_opens_the_guest_and_says_what_to_do_there(self):
        with TemporaryDirectory() as checkout:
            receipt(checkout, state='setup-assistant-required')
            with mock.patch.object(mac_guest.MacOSVM, 'ensure') as ensure, \
                    mock.patch.object(mac_guest.MacOSVM, 'power') as power, \
                    mock.patch.object(mac_guest.MacOSVM, 'open_console') as console, \
                    mock.patch.object(mac_guest, 'status', return_value=dict(ready=False)), \
                    mock.patch.object(mac_guest, 'install_xcode') as install:
                result = mac_guest.setup(checkout=checkout)
            ensure.assert_called_once()
            power.assert_called_once_with('start')
            console.assert_called_once()
            install.assert_not_called()
            self.assertIn('Remote Login', result['next_step'])
            self.assertIn('mac_guest connect', result['next_step'])

    def test_a_connected_guest_without_xcode_gets_the_recorded_archive(self):
        with TemporaryDirectory() as checkout:
            xip = Path(checkout) / 'Xcode_15.4.xip'
            xip.write_bytes(b'xip')
            receipt(checkout, user='builder', host='10.0.0.2', xcode_media=dict(media=str(xip), sha256='0' * 64))
            with mock.patch.object(mac_guest.MacOSVM, 'ensure'), \
                    mock.patch.object(mac_guest, 'ensure_running', return_value={}), \
                    mock.patch.object(mac_guest, 'guest_facts', return_value=dict(problem='no Xcode')), \
                    mock.patch.object(mac_guest, 'status', return_value=dict(ready=True)), \
                    mock.patch.object(mac_guest, 'install_xcode') as install:
                result = mac_guest.setup(checkout=checkout)
            install.assert_called_once_with(xip, checkout)
            self.assertEqual(result['setup'], 'ready')

    def test_without_any_xcode_archive_setup_points_to_apple_downloads(self):
        with TemporaryDirectory() as checkout:
            receipt(checkout, user='builder', host='10.0.0.2')
            with mock.patch.object(mac_guest.MacOSVM, 'ensure'), \
                    mock.patch.object(mac_guest, 'ensure_running', return_value={}), \
                    mock.patch.object(mac_guest, 'guest_facts', return_value=dict(problem='no Xcode')), \
                    mock.patch.object(mac_guest, 'status', return_value=dict(ready=False)), \
                    mock.patch.object(mac_guest, 'install_xcode') as install:
                result = mac_guest.setup(checkout=checkout)
            install.assert_not_called()
            self.assertIn(mac_guest.XCODE_DOWNLOADS, result['next_step'])


class NetworkTests(unittest.TestCase):
    def test_the_address_is_the_newest_lease_for_the_guest_mac(self):
        with TemporaryDirectory() as folder:
            leases = Path(folder) / 'leases'
            leases.write_text('[vnic0]\n'
                              '10.211.55.17="100,1800,001c4291e8fb,01001c4291e8fb"\n'
                              '10.211.55.30="300,1800,001c4291e8fb,01001c4291e8fb"\n'
                              '10.211.55.31="400,1800,001c42000000,01001c42000000"\n')
            self.assertEqual(mac_guest.leased_address('00:1C:42:91:E8:FB', leases), '10.211.55.30')
            self.assertEqual(mac_guest.leased_address('001c42ffffff', leases), '')
            self.assertEqual(mac_guest.leased_address('001c4291e8fb', Path(folder) / 'missing'), '')

    def test_ssh_uses_only_the_manager_key_and_a_host_key_pinned_independently_of_the_address(self):
        options = mac_guest.ssh_options('/checkout')
        self.assertIn('/checkout/VM/macos-ssh', options)
        self.assertIn('UserKnownHostsFile=/checkout/VM/macos-known_hosts', options)
        self.assertIn('HostKeyAlias=' + mac_guest.HOST_ALIAS, options)
        self.assertIn('StrictHostKeyChecking=yes', options)
        self.assertIn('BatchMode=yes', options)
        self.assertNotIn('BatchMode=yes', mac_guest.ssh_options('/checkout', batch=False))


class BuildTests(unittest.TestCase):
    def test_signing_and_derived_data_arguments_are_refused(self):
        with TemporaryDirectory() as source:
            for argument in ('DEVELOPMENT_TEAM=ABC', 'CODE_SIGN_IDENTITY=x', '-derivedDataPath'):
                with self.subTest(argument=argument), self.assertRaisesRegex(ValueError, 'signing'):
                    mac_guest.build(source, 'Build/Products/Release-iphoneos/App.app', Path(source) / 'out.zip',
                                    ['-scheme', 'App', argument])
            for product in ('../App.app', 'Build/$(x)/App.app', 'Build/Products/A;B.app'):
                with self.subTest(product=product), self.assertRaisesRegex(ValueError, 'product path'):
                    mac_guest.build(source, product, Path(source) / 'out.zip', [])

    def test_a_build_runs_unsigned_with_the_recorded_xcode_and_always_cleans_up(self):
        commands = []

        def ssh(data, command, **_):
            commands.append(command)
            if 'xcodebuild' in command and fail:
                raise RuntimeError('Guest command failed (65).')
            return subprocess.CompletedProcess([], 0, 'App.app\n' if command.startswith('cd ') else '', '')

        for fail in (False, True):
            commands.clear()
            with self.subTest(fail=fail), TemporaryDirectory() as checkout, \
                    mock.patch.object(mac_guest, 'ensure_running',
                                      return_value=dict(user='builder', host='10.0.0.2', checkout=Path(checkout),
                                                        xcode='/Applications/Xcode_15.4.app')), \
                    mock.patch.object(mac_guest, 'ssh', side_effect=ssh), \
                    mock.patch.object(mac_guest, 'rsync') as rsync, \
                    mock.patch.object(mac_guest, 'scp_from') as fetch:
                source = Path(checkout) / 'source'
                source.mkdir()
                call = lambda source=source, checkout=checkout: mac_guest.build(
                    source, 'Build/Products/Release-iphoneos/*.app', Path(checkout) / 'out.zip',
                    ['-project', 'App.xcodeproj', '-scheme', 'App'], cache='app', checkout=checkout)
                if fail:
                    with self.assertRaisesRegex(RuntimeError, '65'):
                        call()
                    fetch.assert_not_called()
                else:
                    call()
                    fetch.assert_called_once()
                    self.assertIn('ditto -c -k --norsrc --noextattr --keepParent '
                                  'build-manager/cache/app/derived/Build/Products/Release-iphoneos/App.app',
                                  next(c for c in commands if c.startswith('ditto')))
                rsync.assert_called_once()
                build = next(c for c in commands if 'xcodebuild' in c)
                self.assertIn('DEVELOPER_DIR=/Applications/Xcode_15.4.app/Contents/Developer', build)
                self.assertIn('CODE_SIGNING_ALLOWED=NO', build)
                self.assertIn('cd build-manager/cache/app/source &&', build)
                self.assertIn('-derivedDataPath ../derived', build)
                self.assertTrue(rsync.call_args.args[2].endswith(':build-manager/cache/app/source/'))
                self.assertTrue(commands[-1].startswith('rm -rf build-manager/'))
                self.assertNotIn('cache', commands[-1])  # the source and derived data stay for the next build

    def test_build_ios_signs_here_checks_the_app_and_records_its_facts(self):
        facts = dict(app='App.app', bundle_id='com.example.app', minimum_ios='12.0', architectures=['arm64'],
                     xcode='1540', sdk='iphoneos17.5')
        signed = dict(team='TEAM', profile='P', identity='Apple Development: x', bundle_id='com.example.app')
        with TemporaryDirectory() as checkout:
            source = Path(checkout) / 'source'
            (source / 'App.xcodeproj').mkdir(parents=True)
            info = Path(checkout) / 'info.json'
            with mock.patch.object(mac_guest, 'build') as build, \
                    mock.patch('build_manager.apple_resign.resign', return_value=signed) as resign, \
                    mock.patch.object(mac_guest, 'inspect_app', return_value=dict(facts)):
                result = mac_guest.build_ios(source, 'App.xcodeproj', 'App', Path(checkout) / 'App.zip',
                                             minimum_ios='12.0', bundle_id='com.example.app', info=info,
                                             devices=['0' * 40], checkout=checkout)
                arguments = build.call_args.args[3]
                self.assertEqual(build.call_args.args[1], 'Build/Products/Release-iphoneos/*.app')
                self.assertEqual(arguments[:2], ['-project', 'App.xcodeproj'])
                self.assertIn('generic/platform=iOS', arguments)
                self.assertEqual(build.call_args.kwargs['cache'], 'App')
                self.assertEqual(resign.call_args.kwargs['devices'], ['0' * 40])
                self.assertEqual(json.loads(info.read_text()), result)
                self.assertEqual(result['signing']['profile'], 'P')
                for wrong in (dict(minimum_ios='15.0'), dict(bundle_id='com.example.other'),
                              dict(architectures=['armv7'])):
                    with self.subTest(wrong=wrong), \
                            mock.patch.object(mac_guest, 'inspect_app', return_value=dict(facts, **wrong)), \
                            self.assertRaisesRegex(ValueError, 'not the one expected'):
                        mac_guest.build_ios(source, 'App.xcodeproj', 'App', Path(checkout) / 'App.zip',
                                            minimum_ios='12.0', bundle_id='com.example.app', devices=[],
                                            checkout=checkout)

    def test_build_ios_needs_a_project_inside_the_source(self):
        with TemporaryDirectory() as source:
            for project in ('Missing.xcodeproj', '../App.xcodeproj', '/abs/App.xcodeproj'):
                with self.subTest(project=project), self.assertRaisesRegex(ValueError, 'not a project'):
                    mac_guest.build_ios(source, project, 'App', Path(source) / 'App.zip', devices=[])


if __name__ == '__main__':
    unittest.main()
