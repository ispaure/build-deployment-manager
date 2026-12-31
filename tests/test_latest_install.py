# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Installing the newest kept build: the exact file, one app after another, every failure explained."""
import json
import os
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock
import zipfile

from commonUtils.runtime.streams import file_sha256
from build_manager import activity, latest_install
from build_manager.latest_install import CannotInstall

DUO, APP = '00008160-001E79182260000A', 'com.example.app'


class LatestInstallTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for patch in (mock.patch.dict(os.environ, {activity.OVERRIDE: str(self.root / 'activity')}),
                      mock.patch.object(latest_install, 'workspace_root', return_value=self.root / 'work')):
            patch.start()
            self.addCleanup(patch.stop)
        self.package = self.root / 'App.ipa'
        with zipfile.ZipFile(self.package, 'w') as archive:
            archive.writestr('Payload/App.app/Info.plist', plistlib.dumps(dict(CFBundleIdentifier=APP)))
        run = self.root / 'run'
        run.mkdir()
        (run / 'plan.json').write_text(json.dumps(dict(project='Example', source={'commit': 'abc'}, adapter={}, phases=[])))
        self.build = dict(sha256=file_sha256(self.package), paths=[str(self.root / 'gone.ipa'), str(self.package)],
                          run=str(run / 'result.json'), built_at='2026-12-20T08:00:00+00:00')

    def row(self, app=APP, **facts):
        return dict(dict(app=app, project='Example', project_key='example', platform='ios', installer='manager',
                         latest_build=self.build, delivered=self.build), **facts)

    def test_only_the_exact_recorded_file_is_sent(self):
        self.assertEqual(latest_install.choose(self.row(), DUO)[0], self.package)
        self.package.write_bytes(b'rebuilt in place')
        with self.assertRaisesRegex(CannotInstall, 'no longer on this Mac'):
            latest_install.choose(self.row(), DUO)
        self.assertEqual(latest_install.missing_reason(self.row()), '')  # a quick look reads no bytes
        self.package.unlink()
        self.assertIn('no longer on this Mac', latest_install.missing_reason(self.row()))

    def test_a_package_not_signed_for_the_device_is_refused_by_name(self):
        facts = dict(bundle_id=APP, udids=['another'], all_devices=False)
        with mock.patch.object(latest_install, 'package_facts', return_value=facts):
            with self.assertRaisesRegex(CannotInstall, 'not signed for iPhone Duo'):
                latest_install.choose(self.row(), DUO, 'iPhone Duo')
            facts['udids'] = [DUO.replace('-', '').casefold()]
            self.assertEqual(latest_install.choose(self.row(), DUO)[0], self.package)

    def test_the_plan_keeps_the_builds_source_and_pins_its_bytes(self):
        plan = latest_install.manager_plan(self.row(), DUO, label='iPhone Duo', opens=False, token='t')
        ready, install = plan.phases
        self.assertEqual((plan.project, plan.source), ('Example', {'commit': 'abc'}))
        self.assertEqual(install.argv[install.argv.index('--sha256') + 1], self.build['sha256'])
        self.assertEqual((install.effect, install.dependencies), ('deploy', (ready.id,)))
        self.assertNotIn('--open', install.argv)

    def send(self, rows, run):
        bridge = SimpleNamespace(root=self.root, checked_results_directory=lambda: self.root / 'results')
        with mock.patch.object(latest_install, 'rows_for', return_value=(
                dict(id=DUO, label='iPhone Duo', platform='ios', opens=False), rows)), \
                mock.patch('build_manager.bridge.ProjectBridge', return_value=bridge):
            return latest_install.install(None, DUO, run=run)

    def test_one_failure_never_stops_the_next_app_and_shows_in_transfers(self):
        gone = dict(self.build, paths=[])
        rows = [self.row('com.example.gone', latest_build=gone, delivered=gone), self.row()]
        answer = self.send(rows, lambda plan, output, **_: dict(status='passed', phases=[]))
        self.assertEqual([row['status'] for row in answer['results']], ['failed', 'installed'])
        self.assertEqual(answer['status'], 'failed')
        shown = {row['app']: row for row in activity.transfers()}
        self.assertIn('no longer on this Mac', shown['com.example.gone']['detail'])
        self.assertEqual(shown[APP]['state'], 'installed')

    def test_a_runs_device_builds_leave_out_simulator_and_unsigned_packages(self):
        def make(name, sdk, signed):
            path = self.root / name
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('Payload/App.app/Info.plist', plistlib.dumps(dict(
                    CFBundleIdentifier=APP, CFBundleName='App', DTPlatformName=sdk, CFBundleVersion=name)))
                if signed:
                    archive.writestr('Payload/App.app/embedded.mobileprovision', signed)
            return dict(path=str(path), sha256=file_sha256(path))
        run, listed = self.root / 'built', b'<key>ProvisionedDevices</key>'
        run.mkdir()
        (run / 'plan.json').write_text(json.dumps(dict(phases=[dict(id='build', effect='build')])))
        (run / 'result.json').write_text(json.dumps(dict(phases=[dict(id='build', status='passed', artifacts=[
            make('device.ipa', 'iphoneos', listed), make('sim.zip', 'iphonesimulator', b''),
            make('unsigned.ipa', 'iphoneos', b''), make('store.ipa', 'iphoneos', b'<key>Name</key>'),
            make('tv.ipa', 'appletvos', listed)])])))
        self.assertEqual([(row['name'], row['platform'], row['title']) for row in
                          latest_install.device_packages(run / 'result.json')],
                         [('device.ipa', 'ios', 'App'), ('tv.ipa', 'tvos', 'App')])
        package = latest_install.device_packages(run / 'result.json')[0]
        for udids, words in ((['x'], 'Not signed for this device'), ([], 'App Store'), ([DUO.replace('-', '').casefold()], '')):
            with mock.patch.object(latest_install, 'package_facts', return_value=dict(udids=udids, all_devices=False)):
                issue = latest_install.signing_issue(package, DUO)
                self.assertTrue(words in issue if words else not issue, issue)

    def test_projects_left_out_by_name_or_id_are_not_installed(self):
        rows = [self.row(), self.row('com.example.logistics', project='Logistics', project_key='logistics-key')]
        device = dict(id=DUO, label='iPhone Duo', platform='android', opens=False)
        with mock.patch.object(latest_install, 'catalog_entry', return_value=device), \
                mock.patch('build_manager.device_inventory.install_history', return_value=[]), \
                mock.patch('build_manager.device_inventory.device_builds', return_value=[]), \
                mock.patch('build_manager.device_inventory.live_device_builds', return_value=rows), \
                mock.patch('build_manager.device_inventory.updatable', return_value=True), \
                mock.patch.object(latest_install, 'kept_row', return_value=None):
            for exclude in (['logistics'], ['LOGISTICS-KEY']):
                self.assertEqual([row['app'] for row in latest_install.rows_for(None, DUO, exclude=exclude)[1]], [APP])
            self.assertEqual(len(latest_install.rows_for(None, DUO)[1]), 2)
            with self.assertRaisesRegex(ValueError, 'No recorded build'):
                latest_install.rows_for(None, DUO, ['com.example.logistics'], exclude=['Logistics'])

    def test_no_open_never_opens_the_app_whatever_the_catalog_says(self):
        plans = []

        def run(plan, output, **options):
            plans.append(plan)
            return dict(status='passed', phases=[])
        bridge = SimpleNamespace(root=self.root, checked_results_directory=lambda: self.root / 'results')
        device = dict(id=DUO, label='iPhone Duo', platform='ios', opens=True)
        with mock.patch.object(latest_install, 'rows_for', return_value=(device, [self.row()])), \
                mock.patch('build_manager.bridge.ProjectBridge', return_value=bridge), \
                mock.patch.object(latest_install, 'package_facts', return_value=dict(bundle_id=APP)), \
                mock.patch('build_manager.device_install.checked_device'):
            latest_install.install(None, DUO, run=run, opens=False)
            latest_install.install(None, DUO, run=run)
        self.assertNotIn('--open', plans[0].phases[1].argv)
        self.assertIn('--open', plans[1].phases[1].argv)  # the catalog's choice, as before

    def test_several_devices_install_as_each_comes_back_and_one_still_away_stays_pending(self):
        devices = {DUO: dict(id=DUO, label='iPhone Duo', platform='ios', opens=False),
                   'f5f78ef1': dict(id='f5f78ef1', label='NoteAir5C', platform='android', opens=False)}
        back = {DUO: iter([False, True]), 'f5f78ef1': iter([False] * 10)}
        now = [0.0]

        class Cancelled:
            def is_set(self):
                return False

            def wait(self, seconds):
                now[0] += seconds
        installs = []

        def install(registry, device, apps, **options):
            installs.append((device, options['exclude'], options['opens']))
            return dict(device=device, label=devices[device]['label'], status='passed', results=[])
        with mock.patch.object(latest_install, 'catalog_entry', side_effect=lambda registry, device: devices[device]), \
                mock.patch.object(latest_install, 'install', side_effect=install):
            outcome = latest_install.install_devices(
                None, [DUO, 'f5f78ef1', DUO], exclude=['Logistics'], opens=False, wait_minutes=2,
                cancelled=Cancelled(), ready=lambda platform, device: next(back[device]),
                clock=lambda: now[0], poll_seconds=30)
            self.assertEqual(installs, [(DUO, ['Logistics'], False)])
            self.assertEqual(outcome['status'], 'pending')
            self.assertEqual([(row['device'], row['status']) for row in outcome['devices']],
                             [(DUO, 'passed'), ('f5f78ef1', 'pending')])
            self.assertIn('NoteAir5C was not reachable and unlocked within 2 minutes', outcome['devices'][1]['detail'])
            # Without a wait, every device is tried at once, as before.
            installs.clear()
            outcome = latest_install.install_devices(None, [DUO, 'f5f78ef1'], ready=lambda *a: self.fail('probed'))
            self.assertEqual(([row[0] for row in installs], outcome['status']), ([DUO, 'f5f78ef1'], 'passed'))
        with self.assertRaisesRegex(ValueError, 'GONE is not'):
            with mock.patch('build_manager.device_inventory.catalog_devices', return_value=[]):
                latest_install.install_devices(SimpleNamespace(directory=self.root), ['GONE'])

    def test_the_command_takes_several_devices_and_lists_each(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from build_manager.cli import main
        devices = {DUO: dict(id=DUO, label='iPhone Duo', platform='ios', opens=True),
                   'f5f78ef1': dict(id='f5f78ef1', label='NoteAir5C', platform='android', opens=False)}
        seen = []

        def rows_for(registry, device, apps=None, exclude=(), missing=None, new=False):
            seen.append((device, exclude))
            return devices[device], [self.row(build_status='source_differs')]
        with mock.patch.object(latest_install, 'rows_for', side_effect=rows_for), \
                mock.patch.object(latest_install, 'install_devices') as install, \
                redirect_stdout(StringIO()) as output:
            code = main(['--registry', str(self.root / 'registry'), 'install-latest', '--device', DUO,
                         '--device', 'f5f78ef1', '--all', '--exclude', 'Logistics', '--no-open'])
        install.assert_not_called()
        listed = json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual(code, 0)
        self.assertIsNone(listed['installed'])
        self.assertEqual([(row['device'], row['opens_after_install'], row['apps'][0]['app']) for row in listed['devices']],
                         [(DUO, False, APP), ('f5f78ef1', False, APP)])
        self.assertEqual(seen, [(DUO, ['Logistics']), ('f5f78ef1', ['Logistics'])])
        with mock.patch.object(latest_install, 'rows_for', side_effect=rows_for), redirect_stdout(StringIO()) as output:
            main(['--registry', str(self.root / 'registry'), 'install-latest', '--device', DUO, '--all'])
        one = json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual((one['device'], one['opens_after_install'], one['installed']), (DUO, True, None))  # as before
        with mock.patch.object(latest_install, 'install_devices', return_value=dict(status='pending', devices=[
                dict(device=DUO, label='iPhone Duo', status='pending', results=[], detail='away')])) as install, \
                redirect_stdout(StringIO()) as output:
            code = main(['--registry', str(self.root / 'registry'), 'install-latest', '--device', DUO, '--all',
                         '--confirm', '--wait-minutes', '30', '--no-open'])
        self.assertEqual(code, 1)
        self.assertEqual(install.call_args.kwargs['opens'], False)
        self.assertEqual(install.call_args.kwargs['wait_minutes'], 30)
        self.assertEqual(json.loads(output.getvalue().splitlines()[-1])['status'], 'pending')

    def test_an_app_with_no_build_is_reported_and_the_others_still_go(self):
        rows = [self.row()]
        device = dict(id=DUO, label='iPhone Duo', platform='ios', opens=False)
        kept = self.row('com.example.walk', build_status='kept_run', kept_run=str(self.root / 'passed'))
        found = {'com.example.walk': kept, 'com.example.none': None}
        with mock.patch.object(latest_install, 'catalog_entry', return_value=device), \
                mock.patch('build_manager.device_inventory.install_history', return_value=[]), \
                mock.patch('build_manager.device_inventory.device_builds', return_value=[]), \
                mock.patch('build_manager.device_inventory.live_device_builds', return_value=rows), \
                mock.patch.object(latest_install, 'kept_row', side_effect=lambda registry, entry, app: found[app]):
            missing = []
            entry, chosen = latest_install.rows_for(None, DUO, [APP, 'com.example.walk', 'com.example.none'],
                                                    missing=missing)
            self.assertEqual(([row['app'] for row in chosen], missing), ([APP, 'com.example.walk'], ['com.example.none']))
            with self.assertRaisesRegex(ValueError, 'No recorded build to install for: com.example.none'):
                latest_install.rows_for(None, DUO, ['com.example.none'])
            sent = []
            with mock.patch.object(latest_install, '_send', side_effect=lambda registry, entry, rows, operation, **o: (
                    sent.append([row['app'] for row in rows]) or dict(device=DUO, label='iPhone Duo', status='passed',
                                                                         results=[]))):
                outcome = latest_install.install(None, DUO, [APP, 'com.example.walk', 'com.example.none'])
        self.assertEqual(sent, [[APP, 'com.example.walk']])
        self.assertEqual(outcome['status'], 'failed')
        self.assertEqual([(row['app'], row['status']) for row in outcome['results']], [('com.example.none', 'failed')])
        self.assertIn('no passed run kept a package signed for this device', outcome['results'][0]['detail'])

    def test_a_passed_run_that_kept_a_package_for_the_device_is_used(self):
        def make(name):
            run = self.root / name
            run.mkdir()
            (run / 'result.json').write_text('{}')
            return dict(path=str(run / 'result.json'), status='passed' if name != 'failed' else 'failed')
        registry = SimpleNamespace(read=lambda: dict(projects=dict(walk=dict(name='Ferret Walk'))))
        package = dict(app='io.example.walk', platform='ios', file=str(self.package), sha256='s', name='Walk.ipa')
        runs = [make('failed'), make('passed')]
        entry = dict(id=DUO, label='iPhone Duo', platform='ios')
        with mock.patch.object(latest_install, 'device_packages',
                               side_effect=lambda path: [package] if 'passed' in path else []) as packages, \
                mock.patch.object(latest_install, 'signing_issue', return_value=''), \
                mock.patch('build_manager.device_inventory.install_history', return_value=[]), \
                mock.patch.object(latest_install, 'project_apps', return_value=dict(walk=['io.example.walk'])):
            row = latest_install.kept_row(registry, entry, 'io.example.walk', runs=lambda registry, key: runs)
            self.assertEqual([call.args[0] for call in packages.call_args_list], [runs[1]['path']])  # failed runs skipped
            self.assertEqual((row['project'], row['latest_build'], row['kept_run']),
                             ('Ferret Walk', package, str(self.root / 'passed')))
            self.assertIsNone(latest_install.kept_row(registry, entry, 'io.example.other', runs=lambda r, k: runs))
            with mock.patch.object(latest_install, 'signing_issue', return_value='Not signed for this device.'):
                self.assertIsNone(latest_install.kept_row(registry, entry, 'io.example.walk', runs=lambda r, k: runs))

    def test_include_new_adds_apps_whose_presets_list_the_device(self):
        projects = dict(walk=dict(name='Ferret Walk', presets=dict(Phones=dict(run_overrides={
                            'devices.ios': json.dumps([DUO])}))),
                        logistics=dict(name='Logistics', presets=dict(Phones=dict(run_overrides={
                            'devices.ios': json.dumps([DUO])}))),
                        other=dict(name='Other', presets=dict(Phones=dict(run_overrides={'devices.ios': '["x"]'}))))
        registry = SimpleNamespace(read=lambda: dict(projects=projects))
        entry = dict(id=DUO, label='iPhone Duo', platform='ios')
        apps = dict(walk=['io.example.walk'], logistics=['io.example.logistics'], other=['io.example.other'])
        with mock.patch.object(latest_install, 'project_apps', return_value=apps), \
                mock.patch.object(latest_install, 'kept_row', side_effect=lambda registry, entry, app, keys: self.row(
                    app, project_key=keys[0], build_status='kept_run')) as kept:
            rows = latest_install.preset_apps(registry, entry, exclude=['Logistics'])
        self.assertEqual([(row['app'], row['build_status']) for row in rows], [('io.example.walk', 'not_installed')])
        self.assertEqual([call.kwargs['keys'] for call in kept.call_args_list], [['walk']])

    def test_an_app_already_on_its_way_is_skipped(self):
        with activity.Record(activity.TRANSFERS, state='copying', device=DUO, app=APP):
            answer = self.send([self.row()], lambda *_, **__: self.fail('sent twice'))
        self.assertEqual([row['status'] for row in answer['results']], ['skipped'])

    def test_cancelling_one_app_leaves_the_next_one_going(self):
        def run(plan, output, *, cancelled, **_):
            if not seen:
                seen.append(plan)
                activity.request_cancel(next(row['request'] for row in activity.transfers() if row['state'] == 'preparing'))
                self.assertTrue(cancelled.wait(3))
                return dict(status='cancelled', phases=[])
            self.assertFalse(cancelled.is_set())
            return dict(status='passed', phases=[])
        seen = []
        answer = self.send([self.row(), self.row('com.example.two', platform='android')], run)
        self.assertEqual([row['status'] for row in answer['results']], ['cancelled', 'installed'])
        self.assertEqual(answer['status'], 'cancelled')

    def test_a_kept_copy_replaces_a_package_cleanup_removed_and_only_the_newest_stays(self):
        from build_manager import kept_builds
        kept = self.root / 'kept'
        with mock.patch.dict(os.environ, {kept_builds.OVERRIDE: str(kept)}):
            def build(name, day, check='passed'):
                run = self.root / name
                run.mkdir()
                path = run / 'App.ipa'
                with zipfile.ZipFile(path, 'w') as archive:
                    archive.writestr('Payload/App.app/Info.plist', plistlib.dumps(dict(
                        CFBundleIdentifier=APP, DTPlatformName='iphoneos', CFBundleVersion=name)))
                    archive.writestr('Payload/App.app/embedded.mobileprovision', b'<key>ProvisionedDevices</key>')
                (run / 'plan.json').write_text(json.dumps(dict(project='Example', phases=[
                    dict(id='build', effect='build'), dict(id='check', effect='test')])))
                (run / 'result.json').write_text(json.dumps(dict(phases=[
                    dict(id='build', status='passed', finished_at=f'2026-12-{day}T08:00:00+00:00',
                         artifacts=[dict(path=str(path), sha256=file_sha256(path))]), dict(id='check', status=check)])))
                return run / 'result.json', path, file_sha256(path)
            first, _, old = build('one', 20)
            self.assertEqual(kept_builds.keep(first), ['App.ipa'])
            self.assertEqual(kept_builds.keep(first), [])
            second, package, new = build('two', 22)
            kept_builds.keep(second)
            failed, _, bad = build('three', 23, check='failed')
            self.assertEqual(kept_builds.keep(failed), [])
            package.unlink()
            found = latest_install.find_package(dict(sha256=new, paths=[str(package)]))
            self.assertEqual(file_sha256(found), new)
            self.assertEqual((kept_builds.find(old), kept_builds.find(bad)), (None, None))

    def test_a_locked_device_is_named_in_the_reason(self):
        report = dict(status='failed', phases=[dict(id='install', status='failed',
                                                    device_notice=dict(action='Unlock iPhone Duo.'))])
        answer = self.send([self.row()], lambda *_, **__: report)
        self.assertEqual(answer['results'][0]['detail'], 'Unlock iPhone Duo.')


if __name__ == '__main__':
    unittest.main()
