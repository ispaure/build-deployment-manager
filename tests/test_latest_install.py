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
