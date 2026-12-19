# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Retained builds are recognised by content and open only on this host's own tools, never on test infrastructure."""
import hashlib
import json
from pathlib import Path
import plistlib
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from build_manager import app_launch
from build_manager.app_launch import (Launchable, LaunchError, classify, host_issue, launchables,
                                      prepared_copy, simulator_candidates)


def write_zip(path, members):
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(name)
            if isinstance(data, tuple):
                data, mode = data
                info.external_attr = (0o100000 | mode) << 16
            archive.writestr(info, data)
    return path


def mac_app(path, name='Foo'):
    info = plistlib.dumps(dict(CFBundleName=name, CFBundleIdentifier='example.foo',
                               CFBundleSupportedPlatforms=['MacOSX'], LSMinimumSystemVersion='12.0'))
    return write_zip(path, {f'{name}.app/Contents/Info.plist': info,
                            f'{name}.app/Contents/MacOS/{name}': (b'\xcf\xfa\xed\xfe', 0o755)})


def ios_app(path, platform='iphonesimulator', families=(1, 2), prefix=''):
    info = plistlib.dumps(dict(CFBundleDisplayName='Sim Foo', CFBundleIdentifier='example.simfoo',
                               DTPlatformName=platform, MinimumOSVersion='17.0', UIDeviceFamily=list(families)))
    return write_zip(path, {prefix + 'Foo.app/Info.plist': info, prefix + 'Foo.app/Foo': b'binary'})


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def row(step, *paths, status='passed', kind='file'):
    return dict(id=step, status=status, artifacts=[
        dict(path=str(path), original_path=str(path), kind=kind, sha256=digest(path)) for path in paths])


class RecognitionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        app_launch._detected.clear()

    def test_packages_are_recognised_by_content(self):
        apk = write_zip(self.root / 'game.apk', {'AndroidManifest.xml': b'x', 'classes.dex': b'x'})
        exe = self.root / 'Tool.exe'
        exe.write_bytes(b'MZ\x90\x00')
        elf = self.root / 'tool'
        elf.write_bytes(b'\x7fELF\x02\x01')
        windows_zip = write_zip(self.root / 'win.zip', {'Game/Game.exe': b'MZ', 'Game/readme.txt': b'x'})
        linux_zip = write_zip(self.root / 'linux.zip', {'game/run': (b'\x7fELF..', 0o755), 'game/data.bin': b'x'})
        cases = {
            mac_app(self.root / 'mac.zip'): ('macos', 'Foo', 'Foo.app'),
            ios_app(self.root / 'sim.zip'): ('ios-simulator', 'Sim Foo', 'Foo.app'),
            ios_app(self.root / 'sim.ipa', prefix='Payload/'): ('ios-simulator', 'Sim Foo', 'Payload/Foo.app'),
            apk: ('android-emulator', 'game', ''),
            exe: ('windows', 'Tool', ''),
            elf: ('linux', 'tool', ''),
            windows_zip: ('windows', 'Game', 'Game/Game.exe'),
            linux_zip: ('linux', 'run', 'game/run'),
        }
        for path, (target, title, entry) in cases.items():
            with self.subTest(path.name):
                found = classify(path)
                self.assertEqual((found['target'], found['title'], found.get('entry', '')), (target, title, entry))
        found = classify(self.root / 'sim.zip')
        self.assertEqual((found['bundle_id'], found['minimum_os'], found['families']), ('example.simfoo', '17.0', (1, 2)))

    def test_device_builds_symbols_reports_and_ambiguous_archives_are_not_launchable(self):
        device = ios_app(self.root / 'device.zip', platform='iphoneos')
        symbols = write_zip(self.root / 'symbols.zip', {'Foo.app.dSYM/Contents/Info.plist': plistlib.dumps({})})
        two = write_zip(self.root / 'two.zip', {'A.app/Contents/Info.plist': plistlib.dumps({}),
                                                'B.app/Contents/Info.plist': plistlib.dumps({})})
        addon = write_zip(self.root / 'addon.zip', {'addon/__init__.py': b'x'})
        report = self.root / 'report.json'
        report.write_text('{}')
        for path in (device, symbols, two, addon, report, self.root / 'missing.zip'):
            with self.subTest(path.name):
                self.assertIsNone(classify(path))

    def test_runs_list_each_passed_file_once_and_explain_other_systems(self):
        mac = mac_app(self.root / 'mac.zip')
        sim = ios_app(self.root / 'sim.zip')
        elf = self.root / 'tool'
        elf.write_bytes(b'\x7fELF')
        junit = mac_app(self.root / 'junit.zip')
        failed = ios_app(self.root / 'failed.zip', families=(2,))
        phases = [row('build', mac, sim), row('verify', sim), row('linux', elf), row('tests', junit, kind='junit'),
                  row('other', failed, status='failed'), dict(id='plain', status='passed')]
        with patch.object(app_launch.shutil, 'which', return_value='/usr/bin/xcrun'):
            items = launchables(phases, platform='darwin')
        self.assertEqual([(item.step, item.target) for item in items],
                         [('build', 'macos'), ('build', 'ios-simulator'), ('linux', 'linux')])
        self.assertTrue(items[0].available and items[1].available)
        self.assertIn('does not start a virtual machine', items[2].issue)
        self.assertEqual(items[0].label(), 'Launch Foo on this Mac')
        self.assertEqual(items[1].label(), 'Open Sim Foo in iOS Simulator')
        on_linux = launchables(phases, platform='linux')
        self.assertEqual([item.available for item in on_linux], [False, False, True])
        self.assertEqual(host_issue('windows', 'win32'), '')
        self.assertIn('Windows PC', host_issue('windows', 'darwin'))

    def test_moved_run_folder_resolves_artifacts_beside_its_report(self):
        run = self.root / 'moved'
        (run / 'artifacts').mkdir(parents=True)
        app = mac_app(run / 'artifacts' / 'build-0.zip')
        record = row('build', app)
        record['artifacts'][0]['path'] = '/gone/elsewhere/build-0.zip'
        record['artifacts'][0]['original_path'] = '/checkout/out/Foo-macOS.zip'
        (run / 'result.json').write_text(json.dumps(dict(status='passed', phases=[record])))
        items = app_launch.run_launchables(run, platform='darwin')
        self.assertEqual((items[0].path, items[0].name), (str(app), 'Foo-macOS.zip'))


class LatestBuildTests(unittest.TestCase):
    def test_newest_build_of_each_kind_wins_and_other_systems_come_last(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)

            def run(name, *builds):
                directory = root / name
                directory.mkdir()
                paths = []
                for index, make in enumerate(builds):
                    paths.append(make(directory / f'{index}.zip'))
                (directory / 'result.json').write_text(json.dumps(dict(status='passed', phases=[
                    row('build', *paths)])))
                return dict(path=str(directory / 'result.json'), started_at=name)
            newest = run('3-test')
            exe_run = root / 'win'
            exe_run.mkdir()
            exe = exe_run / 'Tool.exe'
            exe.write_bytes(b'MZ')
            (exe_run / 'result.json').write_text(json.dumps(dict(status='passed', phases=[row('win', exe)])))
            rows = [newest, dict(path=str(exe_run / 'result.json')), run('2-sim', ios_app), run('1-both', mac_app, ios_app),
                    dict(path=str(root / 'missing/result.json')), dict(status='no path')]
            with patch.object(app_launch.shutil, 'which', return_value='/usr/bin/xcrun'):
                found = app_launch.latest_builds(rows, platform='darwin')
            self.assertEqual([(item.target, Path(source['path']).parent.name) for item, source in found],
                             [('ios-simulator', '2-sim'), ('macos', '1-both'), ('windows', 'win')])
            self.assertEqual(app_launch.latest_builds(rows, limit=1, platform='darwin'), [])
            # A finished report is read once; a changed one is read again.
            with patch.object(app_launch, 'run_launchables', wraps=app_launch.run_launchables) as reads:
                app_launch.latest_builds(rows, platform='darwin')
                reads.assert_not_called()
                Path(rows[2]['path']).write_text(json.dumps(dict(status='failed', phases=[])))
                again = app_launch.latest_builds(rows, platform='darwin')
                self.assertEqual(reads.call_count, 1)
            self.assertEqual(Path(again[0][1]['path']).parent.name, '1-both')


class CheckoutScriptTests(unittest.TestCase):
    def test_only_this_systems_launch_scripts_are_offered(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('LaunchFoo_MAC.command', 'LaunchFoo_WIN.bat', 'LaunchFoo_LINUX_UV.sh', 'LaunchFoo_LINUX_UV.desktop',
                         'Launch.command', 'PackageSnapshot.command', 'launch_config.ini', 'LaunchFoo_WIN.sh', 'setup.sh'):
                (root / name).write_text('echo\n')
            (root / 'LaunchDir.command').mkdir()

            def names(platform):
                found = app_launch.checkout_launchers(root, 'Foo', platform=platform)
                self.assertTrue(all(item.script and item.available and item.sha256 for item in found))
                return [item.name for item in found]
            self.assertEqual(names('darwin'), ['Launch.command', 'LaunchFoo_MAC.command'])
            self.assertEqual(names('win32'), ['LaunchFoo_WIN.bat'])
            self.assertEqual(names('linux'), ['LaunchFoo_LINUX_UV.sh'])
            self.assertEqual(app_launch.checkout_launchers(root / 'missing', 'Foo'), [])
            item = app_launch.checkout_launchers(root, 'Foo', platform='darwin')[1]
            self.assertEqual(item.label(), 'Launch Foo from its checkout')

            with patch.object(app_launch.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
                self.assertEqual(app_launch.launch(item), 'Started LaunchFoo_MAC.command in Terminal.')
            self.assertEqual(run.call_args.args[0], ['/usr/bin/open', '-a', 'Terminal', item.path])
            windows = app_launch.checkout_launchers(root, 'Foo', platform='win32')[0]
            with patch.object(app_launch, '_detached') as detached:
                app_launch.launch(windows)
            self.assertEqual(detached.call_args.args, (['cmd', '/c', 'start', '', windows.path], root))
            linux = app_launch.checkout_launchers(root, 'Foo', platform='linux')[0]
            with patch.object(app_launch, '_detached') as detached, \
                    patch.object(app_launch.shutil, 'which', side_effect=lambda name: '/usr/bin/xterm' if name == 'xterm' else None):
                self.assertEqual(app_launch.launch(linux), 'Started LaunchFoo_LINUX_UV.sh in xterm.')
            self.assertEqual(detached.call_args.args[0], ['/usr/bin/xterm', '-e', 'bash', linux.path])
            Path(item.path).unlink()
            with self.assertRaisesRegex(LaunchError, 'no longer in the checkout'):
                app_launch.launch(item)


class LaunchCacheTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / 'cache'

    def item(self, path, **values):
        found = classify(path)
        return Launchable(step='build', path=str(path), name=path.name, sha256=digest(path), **found, **values)

    def test_copy_is_verified_reused_and_bounded(self):
        apps = [mac_app(self.root / f'mac{index}.zip', name=f'App{index}') for index in range(4)]
        entry = prepared_copy(self.item(apps[0]), directory=self.cache, keep=2)
        self.assertTrue((entry / 'Contents/Info.plist').is_file())
        if sys.platform != 'win32':
            self.assertTrue((entry / 'Contents/MacOS/App0').stat().st_mode & 0o100)
        marker = entry.parent / '.ready'
        self.assertEqual(prepared_copy(self.item(apps[0]), directory=self.cache, keep=2), entry)
        self.assertTrue(marker.is_file())
        for app in apps[1:]:
            prepared_copy(self.item(app), directory=self.cache, keep=2)
        kept = sorted(path.name for path in self.cache.iterdir() if path.is_dir())
        self.assertEqual(len(kept), 2)

    def test_changed_or_unrecorded_file_is_not_opened(self):
        app = mac_app(self.root / 'mac.zip')
        item = self.item(app)
        app.write_bytes(app.read_bytes() + b'tampered')
        with self.assertRaisesRegex(LaunchError, 'differs from the file the run recorded'):
            prepared_copy(item, directory=self.cache)
        with self.assertRaisesRegex(LaunchError, 'no recorded SHA-256'):
            prepared_copy(Launchable('build', str(app), app.name, '', 'macos', 'Foo'), directory=self.cache)

    def test_other_systems_refuse_before_any_work(self):
        item = Launchable('build', '/x.exe', 'x.exe', 'a' * 64, 'windows', 'X', issue='Built for Windows.')
        with self.assertRaisesRegex(LaunchError, 'Built for Windows'):
            app_launch.launch(item)

    def test_mac_app_opens_from_the_cache(self):
        app = mac_app(self.root / 'mac.zip')
        opened = []
        real = subprocess.run

        def run(argv, **options):
            if argv[0] == '/usr/bin/open':
                opened.append(argv)
                return subprocess.CompletedProcess(argv, 0, '', '')
            return real(argv, **options)
        with patch.object(app_launch, 'launch_directory', return_value=self.cache), \
                patch.object(app_launch.subprocess, 'run', side_effect=run):
            message = app_launch.launch(self.item(app, issue=''))
        self.assertEqual(message, 'Opened Foo on this Mac.')
        self.assertEqual(Path(opened[0][1]).name, 'Foo.app')
        self.assertTrue(Path(opened[0][1]).is_relative_to(self.cache))


class SimulatorChoiceTests(unittest.TestCase):
    def item(self, families=(1, 2), minimum='17.0'):
        return Launchable('build', '/x.zip', 'x.zip', 'a' * 64, 'ios-simulator', 'Foo', entry='Foo.app',
                          bundle_id='example.foo', minimum_os=minimum, families=families)

    def devices(self):
        def device(udid, kind, state='Shutdown', used=''):
            return dict(udid=udid, isAvailable=True, state=state, lastUsedAt=used, name=udid,
                        deviceTypeIdentifier='com.apple.CoreSimulator.SimDeviceType.' + kind)
        return {
            'com.apple.CoreSimulator.SimRuntime.iOS-16-4': [device('OLD', 'iPhone-14', used='2026-12-19')],
            'com.apple.CoreSimulator.SimRuntime.iOS-27-3': [
                device('POOL', 'iPhone-17', state='Booted'), device('RECENT', 'iPhone-17', used='2026-12-18'),
                device('TABLET', 'iPad-A16')],
            'com.apple.CoreSimulator.SimRuntime.iOS-27-0': [device('PHONE', 'iPhone-17', used='2026-12-01')],
            'com.apple.CoreSimulator.SimRuntime.watchOS-27-0': [device('WATCH', 'Apple-Watch')],
        }

    def test_only_xcode_defaults_that_fit_are_chosen_and_test_simulators_never_are(self):
        defaults = {'OLD', 'RECENT', 'TABLET', 'PHONE', 'WATCH'}     # POOL is a ledger-owned shared slot
        rows = simulator_candidates(self.item(), self.devices(), defaults)
        self.assertEqual([row['udid'] for row in rows], ['RECENT', 'PHONE'])
        self.assertEqual([row['udid'] for row in simulator_candidates(self.item((2,)), self.devices(), defaults)],
                         ['TABLET'])
        booted = dict(self.devices())
        booted['com.apple.CoreSimulator.SimRuntime.iOS-27-0'][0]['state'] = 'Booted'
        self.assertEqual(simulator_candidates(self.item(), booted, defaults)[0]['udid'], 'PHONE')

    def test_simulator_launch_boots_installs_and_opens_the_chosen_device(self):
        calls = []

        class Client:
            def devices(self):
                return dict(devices=SimulatorChoiceTests.devices(None))

            def boot(self, udid):
                calls.append(('boot', udid))

            def invoke(self, *arguments, timeout=60):
                calls.append(arguments)
                return ''
        with patch.object(app_launch, 'prepared_copy', return_value=Path('/cache/Foo.app')), \
                patch.object(app_launch, '_user_simulators', return_value=({'RECENT', 'PHONE'}, set())), \
                patch('build_manager.apple_simulators.AppleSimulators', Client), \
                patch.object(app_launch.subprocess, 'run') as run:
            message = app_launch._launch_simulator(self.item(), lambda text: None)
        self.assertEqual(calls, [('boot', 'RECENT'), ('install', 'RECENT', '/cache/Foo.app'),
                                 ('launch', 'RECENT', 'example.foo')])
        self.assertIn('-CurrentDeviceUDID', run.call_args.args[0])
        self.assertEqual(message, 'Opened Foo in the RECENT simulator (iOS 27.3).')

    def test_no_fitting_simulator_says_how_to_add_one(self):
        class Client:
            def devices(self):
                return dict(devices={})
        with patch.object(app_launch, 'prepared_copy', return_value=Path('/cache/Foo.app')), \
                patch.object(app_launch, '_user_simulators', return_value=(set(), set())), \
                patch('build_manager.apple_simulators.AppleSimulators', Client):
            with self.assertRaisesRegex(LaunchError, 'iOS 17.0 or later.*Devices and Simulators'):
                app_launch._launch_simulator(self.item(), lambda text: None)


class AndroidTests(unittest.TestCase):
    item = Launchable('build', '/x.apk', 'x.apk', 'a' * 64, 'android-emulator', 'Game')

    def adb(self, devices, names, install_error=''):
        calls = []

        def fake(adb, *arguments, timeout=60):
            calls.append(arguments)
            if arguments == ('devices',):
                return 'List of devices attached\n' + ''.join(f'{serial}\tdevice\n' for serial in devices)
            if arguments[2:] == ('emu', 'avd', 'name'):
                return names[arguments[1]] + '\nOK\n'
            if arguments[2:4] == ('shell', 'getprop'):
                return '1\n'
            if arguments[2] == 'install' and install_error:
                raise LaunchError(install_error)
            return ''
        return fake, calls

    def run_launch(self, fake, avds=()):
        with patch.object(app_launch, 'android_tools', return_value=(Path('/sdk/platform-tools/adb'), Path('/sdk/emulator/emulator'))), \
                patch.object(app_launch, 'prepared_copy', return_value=Path('/cache/x.apk')), \
                patch.object(app_launch, '_apk_package', return_value='example.game'), \
                patch.object(app_launch, 'user_avds', return_value=list(avds)), \
                patch.object(app_launch, '_start_emulator', return_value='emulator-5560') as start, \
                patch.object(app_launch, '_adb', side_effect=fake):
            return app_launch._launch_android(self.item, lambda text: None), start

    def test_physical_devices_and_test_emulators_are_never_used(self):
        fake, calls = self.adb(['R5CT1234', 'emulator-5554', 'emulator-5556'],
                               {'emulator-5554': 'build-manager-0123abcd', 'emulator-5556': 'Pixel_9'})
        message, start = self.run_launch(fake)
        start.assert_not_called()
        self.assertEqual(message, 'Opened Game in the Pixel_9 emulator.')
        targets = {call[1] for call in calls if call[0] == '-s' and call[2] in ('install', 'shell') and call[3:4] != ('getprop',)}
        self.assertEqual(targets, {'emulator-5556'})
        self.assertNotIn(('-s', 'R5CT1234', 'emu', 'avd', 'name'), calls)

    def test_without_a_user_emulator_running_the_most_recent_avd_starts(self):
        fake, _ = self.adb(['emulator-5554'], {'emulator-5554': 'build-manager-0123abcd'})
        message, start = self.run_launch(fake, avds=['Pixel_9', 'Old'])
        self.assertEqual(start.call_args.args[2], 'Pixel_9')
        self.assertIn('Pixel_9', message)
        fake, _ = self.adb([], {})
        with self.assertRaisesRegex(LaunchError, 'Device Manager'):
            self.run_launch(fake)

    def test_conflicting_install_is_reported_not_removed(self):
        fake, calls = self.adb(['emulator-5556'], {'emulator-5556': 'Pixel_9'},
                               install_error='Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: ...]')
        with self.assertRaisesRegex(LaunchError, 'different signature.*does not remove apps'):
            self.run_launch(fake)
        self.assertFalse(any('uninstall' in call for call in calls))

    def test_avds_skip_test_emulators_and_sort_by_last_use(self):
        with TemporaryDirectory() as folder:
            home = Path(folder)
            for index, name in enumerate(('Old', 'Pixel_9')):
                (home / (name + '.avd')).mkdir()
                import os
                os.utime(home / (name + '.avd'), (1000 + index, 1000 + index))
            listing = subprocess.CompletedProcess([], 0, 'Old\nbuild-manager-ab12\nPixel_9\nINFO | noise\n', '')
            with patch.object(app_launch, 'avd_home', return_value=home), \
                    patch.object(app_launch.subprocess, 'run', return_value=listing):
                self.assertEqual(app_launch.user_avds('/sdk/emulator/emulator'), ['Pixel_9', 'Old'])


class CommandLineTests(unittest.TestCase):
    def test_launch_lists_and_opens_by_index(self):
        from build_manager.cli import main
        with TemporaryDirectory() as folder:
            run = Path(folder)
            app = mac_app(run / 'mac.zip')
            sim = ios_app(run / 'sim.zip')
            (run / 'result.json').write_text(json.dumps(dict(status='passed', phases=[row('build', app, sim)])))
            printed = []
            with patch('build_manager.cli.emit', side_effect=printed.append):
                self.assertEqual(main(['launch', str(run), '--list']), 0)
            self.assertEqual([build['target'] for build in printed[0]['builds']], ['macos', 'ios-simulator'])
            self.assertIsNone(printed[0]['launched'])
            with patch('build_manager.cli.emit', side_effect=printed.append), \
                    patch('build_manager.app_launch.launch', return_value='Opened Sim Foo.') as launch, \
                    patch.object(app_launch, 'host_issue', return_value=''):
                self.assertEqual(main(['launch', str(run), '--index', '1']), 0)
            self.assertEqual(launch.call_args.args[0].target, 'ios-simulator')
            self.assertEqual(printed[1]['message'], 'Opened Sim Foo.')


if __name__ == '__main__':
    unittest.main()
