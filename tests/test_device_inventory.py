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


def install(project, device, sha, moment, version='1.0', *, source='', built_at=''):
    return dict(project=project, device=device, app='com.example.' + project, platform='ios', sha256=sha,
                built_at=built_at, installed_at=moment, version=version, build='1', run='', operation='',
                source_fingerprint=source)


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
    def test_build_age_comes_from_saved_build_of_the_exact_installed_package(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            built_at = '2026-12-08T08:00:00+00:00'
            installed_at = '2026-12-19T11:00:00+00:00'
            prepared, delivery = root / 'prepared-run', root / 'delivery-run'
            write(prepared / 'plan.json', dict(phases=[dict(id='build', effect='build')]))
            build_result = write(prepared / 'result.json', dict(phases=[
                dict(id='build', status='passed', finished_at=built_at,
                     artifacts=[dict(path='retained.zip', sha256='exact-package')])]))
            phases = [install_phase('match', DUO, root / 'missing/duo.json'),
                      install_phase('unknown', IPAD, root / 'missing/ipad.json')]
            write(delivery / 'plan.json', dict(phases=phases))
            write(delivery / 'device-installs/match.json', receipt(DUO, 'exact-package'))
            write(delivery / 'device-installs/unknown.json', receipt(IPAD, 'different-package'))
            delivery_result = write(delivery / 'result.json', dict(phases=[
                dict(id=phase['id'], status='passed', finished_at=installed_at) for phase in phases]))
            registry = SimpleNamespace(read=lambda: {'projects': {'example': {'name': 'Example'}}})
            with mock.patch('build_manager.bridge.ProjectBridge'), \
                    mock.patch('build_manager.test_storage.run_listing', return_value=(root, (), ())), \
                    mock.patch('build_manager.history.recent_runs',
                               return_value=[dict(path=p) for p in (delivery_result, build_result)]):
                rows = device_inventory.install_history(registry)
            self.assertEqual([(row['device'], row['built_at'], row['installed_at']) for row in rows],
                             [(DUO, built_at, installed_at), (IPAD, '', installed_at)])

    def test_source_comparison_uses_saved_files_even_after_workspaces_are_removed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            files = {'main.swift': 'a' * 64, 'icon.png': 'b' * 64}

            def recorded(day, device, source):
                run = root / f'run-{day}'
                phase = install_phase('install', device, root / f'missing-{day}/receipt.json')
                write(run / 'plan.json', dict(phases=[phase], source=source))
                write(run / 'device-installs/install.json', receipt(device, f'package-{day}', build=str(day)))
                result = write(run / 'result.json', dict(phases=[
                    dict(id='install', status='passed', finished_at=f'2026-12-{day}T10:00:00+00:00')]))
                row, = run_installs(result, 'Example')
                return row

            original = recorded(18, DUO, dict(files_sha256=files, run_overrides={'devices.ios': [DUO]}))
            rebuilt = recorded(19, IPAD, dict(files_sha256=dict(reversed(tuple(files.items()))),
                                             run_overrides={'devices.ios': [IPAD]}, settings_sha256='different'))
            changed = recorded(20, IPAD, dict(files_sha256=dict(files, **{'main.swift': 'c' * 64})))
            legacy = recorded(21, IPAD, dict(selection='working-tree', files_sha256={'main.swift': 'invalid'}))
            for later, expected in ((rebuilt, 'same_source'), (changed, 'source_differs'), (legacy, 'source_unknown')):
                with self.subTest(expected=expected):
                    row, = device_builds([later, original], DUO)
                    self.assertEqual(row['build_status'], expected)
                    self.assertEqual(row['newer'], later)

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

    def test_a_read_back_identity_and_a_plain_build_key_are_read(self):
        # Read back from the device, under installed_identity: its build wins over the source's version alone.
        nested = dict(bundle_id='io.example.mobile', source=dict(app_version='0.3.0'),
                      installed_identity=dict(bundleIdentifier='io.example.mobile', version='0.3.1',
                                              bundleVersion='202610254'))
        self.assertEqual(receipt_identity(nested), ('io.example.mobile', '0.3.1', '202610254'))
        flat = dict(device=DUO, bundle_id='io.example.game', version='0.4.7', build='43')
        self.assertEqual(receipt_identity(flat), ('io.example.game', '0.4.7', '43'))

    def test_a_receipt_without_a_status_counts_only_when_it_names_the_device_and_the_app(self):
        from build_manager.device_inventory import recorded_install
        flat = dict(device=DUO, bundle_id='io.example.game', version='0.4.7', build='43')
        self.assertTrue(recorded_install(flat, DUO))
        self.assertTrue(recorded_install(receipt(DUO, 'a'), DUO))
        for refused in (dict(flat, device=IPAD), dict(flat, status='skipped'), dict(device=DUO, version='1'),
                        {k: v for k, v in flat.items() if k != 'device'}, None, []):
            with self.subTest(receipt=refused):
                self.assertFalse(recorded_install(refused, DUO))
        # A Manager receipt that says installed may leave the device implicit.
        self.assertTrue(recorded_install({k: v for k, v in receipt(DUO, 'a').items() if k != 'device'}, DUO))

    def test_an_install_whose_prepared_receipt_is_gone_is_read_from_the_runs_artifacts_copy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / 'run'
            gone = root / 'prepared-1/artifacts/install-ios-device.json'
            other = root / 'prepared-1/artifacts/install-ios-device-2.json'
            write(run / 'plan.json', dict(phases=[install_phase('install-ios-device', DUO, gone),
                                                  install_phase('install-ios-device-2', IPAD, other)]))
            copy = write(run / 'artifacts/install-ios-device-0.json',
                         dict(device=DUO, bundle_id='io.example.game', version='0.4.7', build='43'))
            outside = write(root / 'elsewhere/install-ios-device-2-0.json',
                            dict(device=IPAD, bundle_id='io.example.game', version='0.4.7', build='43'))
            write(run / 'result.json', dict(phases=[
                dict(id='install-ios-device', status='passed', finished_at='2026-12-24T04:38:08+00:00',
                     artifacts=[dict(path=str(copy), original_path=str(gone), kind='file')]),
                # A recorded copy outside the run folder is not this run's evidence.
                dict(id='install-ios-device-2', status='passed', finished_at='2026-12-24T04:40:00+00:00',
                     artifacts=[dict(path=str(outside), original_path=str(other), kind='file')])]))
            rows = run_installs(run / 'result.json', 'Example')
        self.assertEqual([(row['device'], row['app'], row['version'], row['build'], row['installed_at']) for row in rows],
                         [(DUO, 'io.example.game', '0.4.7', '43', '2026-12-24T04:38:08+00:00')])

    def test_executor_keeps_a_plain_receipt_that_names_the_device_and_app(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = write(root / 'workspace/plain.json', dict(device=DUO, bundle_id='io.example.game',
                                                                version='0.4.7', build='43'))
            phase = SimpleNamespace(id='install-ios-device', effect='deploy',
                                    argv=['tool', 'install', '--device', DUO, '--receipt', str(source)])
            keep_install_receipt(phase, root / 'run')
            kept = json.loads((root / 'run/device-installs/install-ios-device.json').read_text(encoding='utf-8'))
            self.assertEqual((kept['device'], kept['build']), (DUO, '43'))
            write(source, dict(device=IPAD, bundle_id='io.example.game'))  # another device: not kept
            keep_install_receipt(SimpleNamespace(id='other', effect='deploy', argv=phase.argv), root / 'run')
            self.assertFalse((root / 'run/device-installs/other.json').exists())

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
    def test_newest_build_per_app_and_neutral_comparison_for_legacy_receipts(self):
        installs = [  # newest first, as install_history returns them
            install('Alpha', IPAD, 'new', '2026-12-19T12:00:00+00:00', '1.1'),
            install('Beta', IPAD, 'same', '2026-12-19T11:00:00+00:00'),
            install('Alpha', DUO, 'old', '2026-12-18T12:00:00+00:00'),
            install('Beta', DUO, 'same', '2026-12-18T11:00:00+00:00'),
            install('Alpha', DUO, 'older', '2026-12-17T12:00:00+00:00'),
        ]
        duo = device_builds(installs, DUO)
        self.assertEqual([(row['project'], row['sha256'], row['build_status']) for row in duo],
                         [('Alpha', 'old', 'source_unknown'), ('Beta', 'same', 'latest')])
        self.assertEqual(duo[0]['newer']['device'], IPAD)
        self.assertEqual([row['build_status'] for row in device_builds(installs, IPAD)], ['latest', 'latest'])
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
    def test_list_warns_for_source_differences_and_explains_equivalent_rebuilds(self):
        from PySide6.QtWidgets import QApplication
        from build_manager.devices_ui import DevicesView, local_time
        QApplication.instance() or QApplication([])
        view = DevicesView(SimpleNamespace(directory='/nonexistent'))
        view.devices = [dict(id=DUO, label='iPhone Duo', platform='ios', opens=False),
                        dict(id=IPAD, label='YAGI-IPAD', platform='ios', opens=True)]
        built_at, installed_at = '2026-12-09T10:00:00+00:00', '2026-12-18T12:00:00+00:00'
        view.installs = [install('Alpha', IPAD, 'new', '2026-12-19T12:00:00+00:00', '1.1', source='a'),
                         install('Alpha', DUO, 'old', installed_at, source='b', built_at=built_at)]
        view.statuses = {DUO: dict(reachable=True, connection='Connected by USB', addresses=['192.168.2.187'],
                                   os='iOS 27.3', model='iPhone Duo', hostname='Marcs-Duo.local')}
        view.update_list()
        rows = [[view.list.topLevelItem(index).text(column) for column in range(3)]
                for index in range(view.list.topLevelItemCount())]
        self.assertEqual(rows, [['iPhone Duo', '1 differs', 'Yes'], ['YAGI-IPAD', 'Latest recorded', '']])
        self.assertEqual(view.fields['IP address'].text(), '192.168.2.187')
        self.assertEqual(view.fields['After install'].text(), 'Leaves the app closed')
        build = view.builds.topLevelItem(0)
        self.assertEqual((build.text(0), build.text(1)), ('Alpha', '1.0 (1)'))
        self.assertEqual([view.builds.headerItem().text(i) for i in range(6)],
                         ['Project', 'Version', 'Built', 'Status', 'Installed', 'Install source'])
        self.assertEqual((build.toolTip(2), build.toolTip(4)), (local_time(built_at), local_time(installed_at)))
        self.assertEqual(build.text(3), 'Source differs')
        self.assertIn('1.1 (1) on YAGI-IPAD', build.toolTip(3))
        view.installs[0]['source_fingerprint'] = 'b'
        view.update_list()
        self.assertEqual(view.list.topLevelItem(0).text(1), 'Same source')
        self.assertTrue(view.list.topLevelItem(0).icon(1).isNull())
        self.assertEqual(view.builds.topLevelItem(0).text(3), 'Same source')
        view.installs[0]['source_fingerprint'] = ''
        view.update_list()
        self.assertEqual(view.list.topLevelItem(0).text(1), '1 unknown')
        self.assertTrue(view.list.topLevelItem(0).icon(1).isNull())
        self.assertEqual(view.builds.topLevelItem(0).text(3), 'Source unknown')
        view.list.setCurrentItem(view.list.topLevelItem(1))
        self.assertEqual(view.builds.topLevelItem(0).text(3), 'Latest recorded')
        self.assertEqual(view.builds.topLevelItem(0).text(2), '—')
        self.assertEqual(view.fields['After install'].text(), 'Opens the app')
        view.stop()


class LatestBuildTests(unittest.TestCase):
    OLD, NEW, OTHER = 'a' * 64, 'b' * 64, 'c' * 64

    def package(self, sha, day, *, step='build', name='App.ipa', run=None):
        return dict(step=step, name=name, sha256=sha, paths=['/kept/' + sha[:4] + '.ipa'],
                    built_at=f'2026-12-{day}T08:00:00+00:00', run=run or 'run-' + day, source_fingerprint='source-' + day)

    def row(self, device, sha, day):
        return dict(install('app', device, sha, f'2026-12-{day}T09:00:00+00:00', source='source-' + day),
                    package='', installer='manager')

    def test_a_build_nothing_received_yet_makes_every_older_copy_updatable(self):
        rows = device_inventory.attach_latest_builds([self.row(DUO, self.OLD, '20')], [
            self.package(self.OLD, '20'), self.package(self.NEW, '22'),
            self.package(self.OTHER, '23', step='simulator', name='App-sim.zip')])
        shown, = device_builds(rows, DUO)
        self.assertEqual(shown['latest_build']['sha256'], self.NEW)
        self.assertEqual((shown['build_status'], shown['newer']['installed_at']), ('source_differs', ''))
        self.assertTrue(device_inventory.updatable(shown))
        self.assertFalse(device_inventory.updatable(dict(shown, source='TestFlight')))

    def test_a_device_keeps_its_own_variant_when_one_run_makes_two(self):
        both = [self.package(self.OLD, '20', name='iPad.ipa', run='r1'), self.package('d' * 64, '20', name='Phone.ipa', run='r1'),
                self.package(self.NEW, '22', name='Phone.ipa', run='r2'), self.package(self.OTHER, '22', name='iPad.ipa', run='r2')]
        rows = device_inventory.attach_latest_builds([self.row(DUO, self.NEW, '22'), self.row(IPAD, self.OLD, '20')], both)
        self.assertEqual([row['latest_build']['sha256'] for row in rows], [self.NEW, self.OTHER])

    def test_a_run_with_a_failed_check_offers_no_build_but_a_failed_delivery_does(self):
        with TemporaryDirectory() as directory:
            run = Path(directory)
            write(run / 'plan.json', dict(phases=[dict(id='build', effect='build'), dict(id='check', effect='test'),
                                                  dict(id='send', effect='deploy')]))
            for check, send, count in (('passed', 'failed', 1), ('failed', 'skipped', 0)):
                result = write(run / 'result.json', dict(phases=[
                    dict(id='build', status='passed', finished_at='2026-12-20T08:00:00+00:00',
                         artifacts=[dict(path='/run/App.ipa', original_path='/work/App.ipa', sha256=self.NEW)]),
                    dict(id='check', status=check), dict(id='send', status=send)]))
                self.assertEqual(len(device_inventory.run_packages(result)), count)


if __name__ == '__main__':
    unittest.main()
