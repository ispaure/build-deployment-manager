# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The Devices page reads install records from saved runs and only lists devices' connections."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from build_manager import device_inventory
from build_manager.device_inventory import (catalog_devices, device_builds, receipt_identity, resolve_local,
                                            run_installs)
from build_manager.executor import keep_install_receipt

DUO, IPAD, BOOX = '00008160-001E79182260000A', '00008027-001511563611002E', 'f5f78ef1'


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding='utf-8')
    return path


def install_phase(phase_id, device, receipt):
    return dict(id=phase_id, effect='deploy', argv=['python', '-m', 'build_manager.device_install', 'install', 'ios',
                                                    '--device', device, '--receipt', str(receipt)])


def receipt(device, sha, version='1.0', build='1', status='installed'):
    return dict(schema=1, device=device, platform='ios', package_sha256=sha, bundleIdentifier='com.example.app',
                version=version, bundleVersion=build, installed=dict(bundleIdentifier='com.example.app',
                                                                     version=version, bundleVersion=build),
                status=status)


def install(project, device, sha, moment, version='1.0'):
    return dict(project=project, device=device, app='com.example.' + project, platform='ios', sha256=sha,
                installed_at=moment, version=version, build='1', run='', operation='')


class CatalogTests(unittest.TestCase):
    def test_devices_come_from_both_catalogs_ios_first(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory) / 'configuration' / 'devices'
            write(folder / 'android.ini', f'[devices]\n{BOOX} = BOOX\n')
            write(folder / 'ios.ini', f'[devices]\n{DUO} = iPhone Duo\n\n[open after install]\n{DUO} = yes\n')
            self.assertEqual(catalog_devices(directory), [
                dict(id=DUO, label='iPhone Duo', platform='ios', opens=True),
                dict(id=BOOX, label='BOOX', platform='android', opens=False)])
            self.assertEqual(catalog_devices(Path(directory) / 'missing'), [])


class RunInstallTests(unittest.TestCase):
    def test_only_passed_installs_with_an_installed_receipt_count_and_the_kept_copy_wins(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace, run = root / 'prepared-1', root / 'run'
            phases = [install_phase('install-1-Duo', DUO, workspace / 'receipts/1.json'),
                      install_phase('install-2-iPad', IPAD, workspace / 'receipts/2.json'),
                      install_phase('install-3-failed', DUO, workspace / 'receipts/3.json'),
                      dict(id='build', effect='build', argv=['make', '--device', DUO, '--receipt', 'x'])]
            write(run / 'plan.json', dict(phases=phases))
            write(run / 'result.json', dict(operation='Build and deliver', phases=[
                dict(id='install-1-Duo', status='passed', finished_at='2026-12-19T10:00:00+00:00'),
                dict(id='install-2-iPad', status='passed', finished_at='2026-12-19T10:05:00+00:00'),
                dict(id='install-3-failed', status='failed'), dict(id='build', status='passed')]))
            # The workspace receipt is gone (retention); the run kept its own copy.
            write(run / 'device-installs/install-1-Duo.json', dict(receipt(DUO, 'aaa'), installed_at='2026-12-19T10:00:01+00:00'))
            write(workspace / 'receipts/2.json', receipt(IPAD, 'bbb', status='skipped'))
            write(workspace / 'receipts/3.json', receipt(DUO, 'ccc'))
            rows = run_installs(run / 'result.json', 'Example')
            self.assertEqual([(row['device'], row['sha256'], row['installed_at']) for row in rows],
                             [(DUO, 'aaa', '2026-12-19T10:00:01+00:00')])
            self.assertEqual(rows[0]['operation'], 'Build and deliver')
            # Older runs without a kept copy still read the workspace receipt, timed by the step.
            write(workspace / 'receipts/2.json', receipt(IPAD, 'bbb'))
            rows = run_installs(run / 'result.json', 'Example')
            self.assertEqual([(row['device'], row['installed_at']) for row in rows],
                             [(DUO, '2026-12-19T10:00:01+00:00'), (IPAD, '2026-12-19T10:05:00+00:00')])

    def test_receipt_identity_reads_manager_and_project_receipts(self):
        self.assertEqual(receipt_identity(receipt(DUO, 'a', '2.0.2', '181')), ('com.example.app', '2.0.2', '181'))
        project_receipt = dict(bundle_id='io.example.mobile', source=dict(app_version='0.3.0'))
        self.assertEqual(receipt_identity(project_receipt), ('io.example.mobile', '0.3.0', ''))
        android = dict(installed=dict(packageName='io.example', versionName='1.4', versionCode=14))
        self.assertEqual(receipt_identity(android), ('io.example', '1.4', '14'))

    def test_executor_keeps_a_passed_install_receipt_with_the_run(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = write(root / 'workspace/receipt.json', receipt(DUO, 'aaa'))
            phase = SimpleNamespace(id='install-1-Duo', effect='deploy',
                                    argv=['python', 'install', '--device', DUO, '--receipt', str(source)])
            keep_install_receipt(phase, root / 'run')
            kept = json.loads((root / 'run/device-installs/install-1-Duo.json').read_text(encoding='utf-8'))
            self.assertEqual((kept['device'], kept['package_sha256'], kept['status']), (DUO, 'aaa', 'installed'))
            self.assertIn('installed_at', kept)
            for other in (SimpleNamespace(id='build', effect='build', argv=phase.argv),
                          SimpleNamespace(id='plain', effect='deploy', argv=['upload']),
                          SimpleNamespace(id='gone', effect='deploy', argv=['x', '--device', DUO, '--receipt',
                                                                             str(root / 'missing.json')])):
                keep_install_receipt(other, root / 'run')
            self.assertEqual(sorted(path.name for path in (root / 'run/device-installs').iterdir()),
                             ['install-1-Duo.json'])


class DeviceBuildTests(unittest.TestCase):
    def test_newest_build_per_project_and_outdated_when_a_newer_package_went_elsewhere(self):
        installs = [  # newest first, as install_history returns them
            install('Alpha', IPAD, 'new', '2026-12-19T12:00:00+00:00', '1.1'),
            install('Beta', IPAD, 'same', '2026-12-19T11:00:00+00:00'),
            install('Alpha', DUO, 'old', '2026-12-18T12:00:00+00:00'),
            install('Beta', DUO, 'same', '2026-12-18T11:00:00+00:00'),
            install('Alpha', DUO, 'older', '2026-12-17T12:00:00+00:00'),
        ]
        duo = device_builds(installs, DUO)
        self.assertEqual([(row['project'], row['sha256'], row['outdated']) for row in duo],
                         [('Alpha', 'old', True), ('Beta', 'same', False)])
        self.assertEqual(duo[0]['newer']['device'], IPAD)
        self.assertEqual([row['outdated'] for row in device_builds(installs, IPAD)], [False, False])
        self.assertEqual(device_builds(installs, BOOX), [])


class LiveAppleInventoryTests(unittest.TestCase):
    def test_development_and_store_builds_use_device_evidence(self):
        apps = {'com.example.Alpha': 'Alpha', 'com.example.Beta': 'Beta', 'com.example.Sample': 'Sample'}
        rows = [dict(bundleIdentifier='com.example.Alpha', version='1.1', bundleVersion='2', builtByDeveloper=False),
                dict(bundleIdentifier='com.example.Beta', version='2.0', bundleVersion='5', betaApp=True),
                dict(bundleIdentifier='com.example.Sample', version='1.0', bundleVersion='1', builtByDeveloper=True),
                dict(bundleIdentifier='com.example.Other', version='1.0', bundleVersion='2', betaApp=True)]
        with mock.patch('build_manager.apple_devices.device_json', return_value={'apps': rows}) as query:
            observed = device_inventory.apple_apps(DUO, apps)
        self.assertIn('--include-all-apps', query.call_args.args[0])
        recorded = [install('Alpha', DUO, 'old', '2026-12-18T11:00:00+00:00'),
                    install('Sample', DUO, 'match', '2026-12-18T10:00:00+00:00'),
                    install('Absent', DUO, 'stale', '2026-12-18T10:00:00+00:00')]
        builds = device_inventory.live_device_builds(recorded, observed, 'ios')
        self.assertEqual([(row['project'], row['source'], row['sha256']) for row in builds], [
            ('Alpha', 'App Store / TestFlight', ''), ('Beta', 'TestFlight', ''), ('Sample', 'Development', 'match')])


class ReachabilityTests(unittest.TestCase):
    def test_only_bonjour_names_are_resolved(self):
        with mock.patch('socket.getaddrinfo') as lookup:
            self.assertEqual(resolve_local('example.com'), [])
            self.assertEqual(resolve_local('bad name.local'), [])
            lookup.assert_not_called()
            lookup.return_value = [(2, 1, 6, '', ('169.254.1.2', 0)), (2, 1, 6, '', ('192.168.2.28', 0))]
            self.assertEqual(resolve_local('iPhone-15-Pro-Max.local'), ['192.168.2.28', '169.254.1.2'])

    def test_ios_status_reads_the_paired_device_list(self):
        listed = dict(devices=[
            dict(identifier='core-duo', hardwareProperties=dict(udid=DUO, marketingName='iPhone Duo'),
                 deviceProperties=dict(name='Marc’s Duo', osVersionNumber='27.3'),
                 connectionProperties=dict(transportType='wired', tunnelState='connected',
                                           potentialHostnames=['Marcs-Duo.coredevice.local'])),
            dict(identifier='core-ipad', hardwareProperties=dict(udid=IPAD),
                 deviceProperties=dict(osVersionNumber='26.7.1'),
                 connectionProperties=dict(transportType='localNetwork', tunnelState='disconnected',
                                           potentialHostnames=['YAGI-IPAD.coredevice.local'],
                                           lastConnectionDate='2026-12-20T00:18:00.000Z'))])
        addresses = {'Marcs-Duo.local': ['192.168.2.187'], 'YAGI-IPAD.local': []}
        with mock.patch('build_manager.apple_devices.device_json', return_value=listed), \
                mock.patch.object(device_inventory, 'resolve_local', side_effect=lambda name: addresses[name]):
            statuses = device_inventory.ios_status([DUO, IPAD, 'missing'])
        self.assertEqual((statuses[DUO]['reachable'], statuses[DUO]['connection'], statuses[DUO]['addresses'],
                          statuses[DUO]['os'], statuses[DUO]['hostname']),
                         (True, 'Connected by USB', ['192.168.2.187'], 'iOS 27.3', 'Marcs-Duo.local'))
        self.assertEqual((statuses[IPAD]['reachable'], statuses[IPAD]['connection']), (False, 'Not reachable'))
        self.assertEqual(statuses['missing'], dict(reachable=False, connection='Not paired with this Mac'))
        with mock.patch('build_manager.apple_devices.device_json', side_effect=RuntimeError('no Xcode')):
            self.assertIsNone(device_inventory.ios_status([DUO])[DUO]['reachable'])

    def test_android_without_adb_is_unknown_not_unreachable(self):
        with mock.patch('build_manager.device_install.adb', side_effect=ValueError('adb missing')):
            self.assertEqual(device_inventory.android_status([BOOX])[BOOX]['reachable'], None)


class DevicesViewTests(unittest.TestCase):
    def test_list_shows_outdated_counts_and_the_selected_device_builds(self):
        from PySide6.QtWidgets import QApplication
        from build_manager.devices_ui import DevicesView
        QApplication.instance() or QApplication([])
        view = DevicesView(SimpleNamespace(directory='/nonexistent'))
        view.devices = [dict(id=DUO, label='iPhone Duo', platform='ios', opens=False),
                        dict(id=IPAD, label='YAGI-IPAD', platform='ios', opens=True)]
        view.installs = [install('Alpha', IPAD, 'new', '2026-12-19T12:00:00+00:00', '1.1'),
                         install('Alpha', DUO, 'old', '2026-12-18T12:00:00+00:00')]
        view.statuses = {DUO: dict(reachable=True, connection='Connected by USB', addresses=['192.168.2.187'],
                                   os='iOS 27.3', model='iPhone Duo', hostname='Marcs-Duo.local')}
        view.update_list()
        rows = [[view.list.topLevelItem(index).text(column) for column in range(3)]
                for index in range(view.list.topLevelItemCount())]
        self.assertEqual(rows, [['iPhone Duo', '1 outdated', 'Yes'], ['YAGI-IPAD', 'Up to date', '']])
        self.assertEqual(view.fields['IP address'].text(), '192.168.2.187')
        self.assertEqual(view.fields['After install'].text(), 'Leaves the app closed')
        build = view.builds.topLevelItem(0)
        self.assertEqual((build.text(0), build.text(1)), ('Alpha', '1.0 (1)'))
        self.assertTrue(build.text(3).startswith('Outdated · 1.1 (1) went to YAGI-IPAD'))
        view.list.setCurrentItem(view.list.topLevelItem(1))
        self.assertEqual(view.builds.topLevelItem(0).text(3), 'Up to date')
        self.assertEqual(view.fields['After install'].text(), 'Opens the app')
        view.stop()


if __name__ == '__main__':
    unittest.main()
