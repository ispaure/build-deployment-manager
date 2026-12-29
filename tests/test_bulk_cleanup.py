# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Bulk clean up sizes every project's recommended caches and removes them through their owners."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

from commonUtils.runtime.operations import OperationCancelled

from build_manager.bulk_cleanup import (CLONE, HELD, NEWEST, PINNED, RECENT, ProjectAnalysis, analyze_all,
                                        analyze_project, clean_all, kept_label, top_level, totals)
from test_storage_cleanup import FixtureProject


class Registrations:
    """A registry stand-in listing fixture projects by key."""

    def __init__(self, projects):
        self.projects = projects

    def read(self):
        return dict(projects={key: dict(name=key, root=str(getattr(project, 'root', '')))
                              for key, project in self.projects.items()})

    def open(self, _registry, key):
        project = self.projects[key]
        if isinstance(project, Exception):
            raise project
        return project


class BulkCleanupTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix='bulk-cleanup-contract-')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        settings = patch.dict(os.environ, COMMONUTILS_STORAGE_ROOT=str(self.root / 'commonutils'))
        settings.start()
        self.addCleanup(settings.stop)
        index = patch('build_manager.storage_inventory.storage_index_path',
                      return_value=self.root / 'storage-index.sqlite3')
        index.start()
        self.addCleanup(index.stop)
        # Never read this Mac's own Xcode cache; tests that need one make it.
        self.derived = self.root / 'DerivedData'
        self.derived.mkdir()
        derived = patch('build_manager.xcode_derived_data.default_root', return_value=self.derived)
        derived.start()
        self.addCleanup(derived.stop)
        # Nor its temp folder, where xctrace leaves kernel traces.
        self.user_temp = self.root / 'user-temp'
        self.user_temp.mkdir()
        traces = patch('build_manager.instruments_scratch.default_root', return_value=self.user_temp)
        traces.start()
        self.addCleanup(traces.stop)
        recording = patch('build_manager.instruments_scratch.recording', return_value=False)
        recording.start()
        self.addCleanup(recording.stop)
        # Nor CoreDevice's stashed install copies.
        self.coredevice = self.root / 'AppInstallationBinaryDeltas'
        for name, value in (('default_root', self.coredevice), ('installing', False)):
            stub = patch('build_manager.coredevice_deltas.' + name, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)

    def project(self, name, caches=(), builds=()):
        folder = self.root / name
        folder.mkdir()
        project = FixtureProject(folder)
        project.groups['Rebuildable caches'] = project.root / 'caches'
        project.groups['Rebuildable caches'].mkdir()
        for cache in caches:
            path = project.output(cache, group='Rebuildable caches')
            (path / 'blob').write_bytes(b'x' * 64 * 1024)
        for build in builds:
            project.output(build)
        return project

    def test_analysis_sizes_caches_and_build_outputs_separately(self):
        project = self.project('one', caches=('compile', 'gradle'), builds=('package',))
        analysis = analyze_project(project, key='one', name='One')
        self.assertEqual(sorted(Path(row['path']).name for row in analysis.cache_rows), ['compile', 'gradle'])
        self.assertEqual(sorted(Path(row['path']).name for row in analysis.output_rows),
                         ['compile', 'gradle', 'package'])
        self.assertGreater(analysis.cache_bytes, 2 * 64 * 1024 - 1)
        self.assertGreater(analysis.build_bytes, 0)
        self.assertEqual(analysis.saved(), analysis.cache_bytes + analysis.build_bytes)
        self.assertEqual(analysis.saved(builds=False), analysis.cache_bytes)
        self.assertGreater(analysis.project_bytes, analysis.saved())
        self.assertEqual(analysis.after(), analysis.project_bytes - analysis.saved())
        self.assertEqual(analysis.unknown(), 0)
        self.assertTrue((project.root / 'caches/compile').is_dir(), 'Analysis must not remove anything')
        self.assertEqual(project.calls, [])

    def test_orphaned_xcode_build_data_counts_as_caches_and_is_removed(self):
        import plistlib
        project = self.project('one')
        gone = project.root / 'tmp/build-manager/runs/prepared-0/work/App.xcodeproj'
        folder = self.derived / 'App-abc'
        folder.mkdir()
        (folder / 'info.plist').write_bytes(plistlib.dumps(dict(WorkspacePath=str(gone))))
        (folder / 'Build').mkdir()
        (folder / 'Build/blob').write_bytes(b'x' * 64 * 1024)
        old = os.stat(folder).st_mtime - 7200
        os.utime(folder, (old, old))
        analysis = analyze_project(project, key='one', name='One')
        self.assertEqual([row['path'] for row in analysis.xcode_rows], [str(folder)])
        self.assertGreaterEqual(analysis.cache_bytes, 64 * 1024)
        self.assertEqual(analysis.build_bytes, 0)
        self.assertTrue(analysis.cleanable(builds=False, evidence=False))
        self.assertTrue(folder.is_dir(), 'Analysis must not remove anything')
        results = clean_all(Registrations(dict(one=project)), [analysis], builds=False,
                            open_project=Registrations(dict(one=project)).open)
        self.assertFalse(folder.exists())
        self.assertIn(str(folder), results['one']['removed'])
        self.assertGreaterEqual(results['one']['regained'], 64 * 1024)

    def test_older_builds_count_as_builds_and_go_through_a_latest_only_pass(self):
        project = self.project('one')
        older = str(project.root / 'tmp/build-manager/runs/prepared-old')
        calls = []

        def call(action, **values):
            calls.append((action, values.get('apply', False), values.get('latest')))
            if values.get('apply'):
                return dict(status='passed', removed=[older + '/source'],
                            skipped=[dict(workspace=older + '-held', reason='A saved run still needs it.')])
            return dict(status='preview', entries=[
                dict(workspace='prepared-old', path=older, action='compact', bytes=5000, reason='Older'),
                dict(workspace='prepared-held', path=older + '-held', action='keep', bytes=7000, reason='Held')])
        project.supports_action = lambda action: action == 'storage_retention'
        project.call = call
        analysis = analyze_project(project, key='one', name='One')
        self.assertEqual([row['path'] for row in analysis.retention_rows], [older])
        self.assertEqual(analysis.build_bytes, 5000)
        self.assertTrue(analysis.cleanable(evidence=False))
        self.assertFalse(analysis.cleanable(builds=False, evidence=False))
        self.assertEqual(calls, [('storage_retention', False, True)])
        registry = Registrations(dict(one=project))
        clean_all(registry, [analysis], builds=False, open_project=registry.open)
        self.assertEqual(calls, [('storage_retention', False, True)], 'Caches only leaves older builds alone')
        results = clean_all(registry, [analysis], open_project=registry.open)
        self.assertEqual(calls[-1], ('storage_retention', True, True))
        self.assertEqual(results['one']['regained'], 5000)
        self.assertIn(older + '/source', results['one']['removed'])
        self.assertTrue(any('still needs' in reason for reason in results['one']['skipped']))

    def test_pinned_build_output_is_not_offered(self):
        project = self.project('one', builds=('package', 'release'))
        (project.root / 'outputs/release/.keep').touch()
        analysis = analyze_project(project, key='one', name='One')
        self.assertEqual([Path(row['path']).name for row in analysis.output_rows], ['package'])
        self.assertFalse(analysis.cleanable(builds=False))

    def test_nested_selected_rows_count_once(self):
        rows = [dict(key='a', parent_key=None), dict(key='b', parent_key='x'), dict(key='c', parent_key='b')]
        by_key = {'x': dict(key='x', parent_key='a')}
        self.assertEqual([row['key'] for row in top_level(rows, by_key)], ['a'])

    def test_totals_add_current_saved_and_after(self):
        analyses = [ProjectAnalysis('a', 'A', '/a', 1000, 300, 700, cache_rows=({},), output_rows=({}, {})),
                    ProjectAnalysis('b', 'B', '/b', 500, 0, 200, output_rows=({},)),
                    ProjectAnalysis('c', 'C', '/c', 0, 50, 50, cache_rows=({},), error='missing')]
        self.assertEqual(totals(analyses), dict(current=1500, saved=900, after=600, kept=0))
        self.assertEqual(totals(analyses, builds=False), dict(current=1500, saved=300, after=1200, kept=0))
        self.assertEqual([item.cleanable(builds=False) for item in analyses], [True, False, False])

    def test_evidence_and_kept_space_add_to_the_plan(self):
        analyses = [ProjectAnalysis('a', 'A', '/a', 1000, 100, 300, cache_rows=({},), output_rows=({},),
                                    evidence_bytes=400, evidence_rows=({},), kept=((RECENT, 200), (HELD, 50)))]
        self.assertEqual(analyses[0].saved(), 700)
        self.assertEqual(analyses[0].saved(evidence=False), 300)
        self.assertEqual(analyses[0].saved(builds=False), 500)
        self.assertEqual(analyses[0].kept_bytes, 250)
        self.assertEqual(totals(analyses), dict(current=1000, saved=700, after=300, kept=250))
        only_evidence = ProjectAnalysis('b', 'B', '/b', 10, evidence_bytes=5, evidence_rows=({},))
        self.assertTrue(only_evidence.cleanable(builds=False))
        self.assertFalse(only_evidence.cleanable(evidence=False))

    def test_owner_reasons_group_into_actionable_labels(self):
        self.assertEqual(kept_label('Recently written'), RECENT)
        self.assertEqual(kept_label('Recent or newest unfinished preparation; kept by count or age.'), NEWEST)
        self.assertEqual(kept_label('Saved run 2026-x still needs this workspace.'), HELD)
        self.assertEqual(kept_label('Run is saved for review or continuation'), HELD)
        self.assertEqual(kept_label('Contains a source checkout'), CLONE)
        self.assertEqual(kept_label('Contains a Git clone with commits that are not on its remote'), CLONE)
        self.assertEqual(kept_label('Pinned by .keep'), PINNED)

    def test_saved_run_files_are_cleaned_and_held_runs_are_kept(self):
        project = self.project('one', caches=('compile',))
        done = project.saved_run('20261201-000000-check-aaaaaaaa')
        held = project.saved_run('20261201-000001-check-bbbbbbbb', status='awaiting_review')
        analysis = analyze_project(project, key='one', name='One')
        self.assertEqual([row['path'] for row in analysis.evidence_rows], [str(done)])
        self.assertGreater(analysis.evidence_bytes, 0)
        self.assertEqual([label for label, _ in analysis.kept], [HELD])
        self.assertEqual(analysis.kept_rows[0][0], str(held))
        self.assertGreater(analysis.saved(), analysis.saved(evidence=False))
        registry = Registrations({'one': project})
        results = clean_all(registry, [analysis], builds=False, open_project=registry.open)
        self.assertEqual(results['one']['failed'], [])
        self.assertEqual(results['one']['regained'], analysis.cache_bytes + analysis.evidence_bytes)
        self.assertEqual(sorted(path.name for path in done.iterdir() if not path.name.endswith('.lock')),
                         ['junit.xml', 'plan.json', 'receipt.json', 'result.json'])
        self.assertTrue((held / 'screen.png').is_file(), 'A run awaiting review keeps its files')
        again = analyze_project(project, key='one', name='One')
        self.assertEqual(again.evidence_rows, ())

    def test_saved_run_files_are_cleaned_before_workspaces_that_retire_their_runs(self):
        from types import SimpleNamespace
        analysis = ProjectAnalysis('a', 'A', '/a', 100, 0, 10, output_rows=({'path': '/a/w'},),
                                   evidence_bytes=5, evidence_rows=({'path': '/a/r', 'action': {}},))
        actions = []

        def preview(_project, rows, action, **_options):
            actions.append(action)
            return SimpleNamespace(rows=tuple(rows), skipped=())
        with patch('build_manager.storage_cleanup.prepare_preview', side_effect=preview), \
                patch('build_manager.storage_cleanup.execute', return_value=dict(removed=[], skipped=[], failed=[])):
            from build_manager.bulk_cleanup import clean_project
            clean_project(object(), analysis, cache=SimpleNamespace(invalidate=lambda path: None))
        self.assertEqual(actions, ['bulky', 'outputs'])

    def test_caches_only_choice_skips_saved_run_files(self):
        project = self.project('one', caches=('compile',))
        run = project.saved_run('20261201-000000-check-aaaaaaaa')
        registry = Registrations({'one': project})
        analyses = analyze_all(registry, open_project=registry.open)
        clean_all(registry, analyses, builds=False, evidence=False, open_project=registry.open)
        self.assertTrue((run / 'screen.png').is_file())
        self.assertEqual(self.remaining(project.root / 'caches'), [])

    def test_analyze_all_records_a_failing_project_and_continues(self):
        good = self.project('good', caches=('compile',))
        registry = Registrations({'broken': ValueError('Checkout is missing'), 'good': good})
        published = []
        results = analyze_all(registry, open_project=registry.open, publish=published.append)
        self.assertEqual([item.key for item in results], ['broken', 'good'])
        self.assertEqual(results[0].error, 'Checkout is missing')
        self.assertFalse(results[0].cleanable())
        self.assertTrue(results[1].cleanable())
        self.assertEqual(published, results)

    def test_analyze_all_stops_when_cancelled(self):
        registry = Registrations({'one': self.project('one', caches=('compile',))})
        with self.assertRaises(OperationCancelled):
            analyze_all(registry, open_project=registry.open, cancelled=lambda: True)

    def remaining(self, folder):
        return sorted(path.name for path in folder.iterdir() if not path.name.endswith('.lock'))

    def test_caches_only_keeps_build_outputs(self):
        one = self.project('one', caches=('compile',), builds=('package',))
        two = self.project('two', caches=('gradle', 'swift'))
        empty = self.project('empty', builds=('package',))
        registry = Registrations({'one': one, 'two': two, 'empty': empty})
        analyses = analyze_all(registry, open_project=registry.open)
        self.assertFalse(analyses[2].cleanable(builds=False))
        events = []
        results = clean_all(registry, analyses, builds=False, open_project=registry.open,
                            publish=lambda key, result: events.append((key, result is None)))
        self.assertEqual(events, [('one', True), ('one', False), ('two', True), ('two', False)])
        self.assertNotIn('empty', results)
        for analysis, project in zip(analyses, (one, two)):
            self.assertEqual(results[analysis.key]['failed'], [])
            self.assertEqual(self.remaining(project.root / 'caches'), [])
            self.assertEqual(results[analysis.key]['regained'], analysis.cache_bytes)
        self.assertEqual(self.remaining(one.root / 'outputs'), ['package'])
        self.assertEqual(self.remaining(empty.root / 'outputs'), ['package'])
        again = analyze_all(registry, open_project=registry.open)
        self.assertEqual(totals(again, builds=False)['saved'], 0)

    def test_clean_all_removes_caches_and_build_outputs_but_keeps_pinned_ones(self):
        one = self.project('one', caches=('compile',), builds=('package', 'release'))
        (one.root / 'outputs/release/.keep').touch()
        empty = self.project('empty', builds=('package',))
        registry = Registrations({'one': one, 'empty': empty})
        reports, steps = [], []
        analyses = analyze_all(registry, open_project=registry.open,
                               report=lambda *args: reports.append(args), step=lambda *args: steps.append(args))
        # Each project is named from its first report, and its step restarts before the project opens.
        self.assertEqual(reports[0], (0, 2, 'one · Reading project storage…'))
        self.assertIn((1, 2, 'empty · Reading project storage…'), reports)
        self.assertEqual(steps.count((0, 0, 'Reading project storage…')), 2)
        reports, steps = [], []
        results = clean_all(registry, analyses, open_project=registry.open,
                            report=lambda *args: reports.append(args), step=lambda *args: steps.append(args))
        self.assertEqual(reports[0], (0, 2, 'one · Opening project…'))
        self.assertIn((1, 2, 'empty · Opening project…'), reports)
        self.assertEqual(steps.count((0, 0, 'Opening project…')), 2)
        self.assertEqual(results['one']['failed'], [])
        self.assertEqual(results['one']['regained'], analyses[0].saved())
        self.assertEqual(results['empty']['regained'], analyses[1].saved())
        self.assertEqual(self.remaining(one.root / 'caches'), [])
        self.assertEqual(self.remaining(one.root / 'outputs'), ['release'])
        self.assertEqual(self.remaining(empty.root / 'outputs'), [])
        self.assertEqual(totals(analyze_all(registry, open_project=registry.open))['saved'], 0)

    def test_clean_all_removes_idle_instruments_traces_in_their_own_row(self):
        from build_manager.bulk_cleanup import INSTRUMENTS
        one = self.project('one', caches=('compile',))
        trace = self.user_temp / 'instrumentsAb12Cd.ktrace'
        trace.write_bytes(b'k' * 8192)
        old = time.time() - 3600
        os.utime(trace, (old, old))
        registry = Registrations({'one': one})
        published = []
        results = clean_all(registry, analyze_all(registry, open_project=registry.open), open_project=registry.open,
                            publish=lambda key, result: published.append(key))
        self.assertFalse(trace.exists())
        self.assertEqual(results[INSTRUMENTS]['removed'], [str(trace)])
        self.assertGreater(results[INSTRUMENTS]['regained'], 0)
        self.assertEqual(published[-1], INSTRUMENTS)

    def test_clean_all_removes_superseded_coredevice_copies_in_their_own_row(self):
        from build_manager.bulk_cleanup import COREDEVICE
        old = time.time() - 3600
        copies = []
        for index, build in enumerate('ab'):
            copy = (self.coredevice / 'org.example.app' / (build * 64) / ('7AF43CD1-3BEA-461C-8558-07BB150E256' + '5')
                    / 'org.example.app/Stashed/App.app')
            copy.mkdir(parents=True)
            (copy / 'App').write_bytes(b'x' * 8192)
            os.utime(copy.parents[2], (old + index, old + index))
            copies.append(copy.parents[2])
        registry = Registrations({})
        published = []
        results = clean_all(registry, [], open_project=registry.open,
                            publish=lambda key, result: published.append(key))
        self.assertEqual(results[COREDEVICE]['removed'], [str(copies[0])])
        self.assertGreater(results[COREDEVICE]['regained'], 0)
        self.assertFalse(copies[0].parent.exists())
        self.assertTrue(copies[1].is_dir())
        self.assertEqual(published[-1], COREDEVICE)

    def test_clean_all_stops_before_the_next_project(self):
        one = self.project('one', caches=('compile',))
        two = self.project('two', caches=('gradle',))
        registry = Registrations({'one': one, 'two': two})
        analyses = analyze_all(registry, open_project=registry.open)
        stop = Event()

        def publish(key, result):
            if result is not None:
                stop.set()
        results = clean_all(registry, analyses, open_project=registry.open, cancelled=stop.is_set,
                            publish=publish)
        self.assertEqual(results['one']['failed'], [])
        self.assertFalse((one.root / 'caches/compile').exists())
        self.assertTrue(results['two']['cancelled'])
        self.assertEqual(results['two']['regained'], 0)
        self.assertTrue((two.root / 'caches/gradle').is_dir())

    def test_a_cache_that_changed_after_analysis_is_kept(self):
        project = self.project('one', caches=('compile',))
        registry = Registrations({'one': project})
        analyses = analyze_all(registry, open_project=registry.open)
        # Replace the reviewed folder: a new inode is a different location.
        cache = project.root / 'caches/compile'
        import shutil
        shutil.rmtree(cache)
        project.output('compile', group='Rebuildable caches')
        results = clean_all(registry, analyses, open_project=registry.open)
        self.assertEqual(results['one']['regained'], 0)
        self.assertTrue(results['one']['skipped'])
        self.assertTrue(cache.is_dir())

    def test_simulators_are_sized_by_owner_with_apps_dead_copies_and_a_call(self):
        import plistlib
        from build_manager.bulk_cleanup import (RECORDED, UNOWNED, XCODE_DEFAULT, analyze_simulators,
                                                notable_simulators, project_simulator_bytes, simulator_call,
                                                simulator_totals)
        default, empty, recorded, hand_made = (f'{digit}' * 8 + '-0000-4000-8000-' + '0' * 12
                                               for digit in '1234')
        devices = self.root / 'Devices'
        devices.mkdir()
        (devices / 'device_set.plist').write_bytes(plistlib.dumps(dict(DefaultDevices={
            'com.apple.CoreSimulator.SimRuntime.iOS-27-3': {'iPhone': default, 'iPad': empty}})))
        for udid, name, app, dead in ((default, 'iPhone 17e', 'Portal2', True), (empty, 'iPad (A16)', None, False),
                                      (recorded, 'P2 iPad', 'Portal2', False), (hand_made, 'Scratch', None, False)):
            folder = devices / udid
            folder.mkdir()
            (folder / 'device.plist').write_bytes(plistlib.dumps(dict(
                UDID=udid, name=name, runtime='com.apple.CoreSimulator.SimRuntime.iOS-27-3')))
            if app:
                bundle = folder / 'data/Containers/Bundle/Application/X' / (app + '.app')
                bundle.mkdir(parents=True)
                (bundle / 'payload').write_bytes(b'x' * 64 * 1024)
            if dead:
                copies = folder / 'data/Library/Caches/com.apple.containermanagerd/Dead/copy'
                copies.mkdir(parents=True)
                (copies / 'payload').write_bytes(b'x' * 32 * 1024)
        records = [dict(id='a', udid=recorded.lower(), name='P2 iPad', project='Portal 2', project_id='p2')]
        with patch('subprocess.run', side_effect=AssertionError('booted is given; nothing runs')):
            rows = analyze_simulators(devices, records=records, booted=frozenset({empty}))
        by_name = {row.name: row for row in rows}
        self.assertEqual((by_name['iPhone 17e'].owner, by_name['P2 iPad'].owner, by_name['Scratch'].owner),
                         (XCODE_DEFAULT, RECORDED, UNOWNED))
        self.assertEqual(by_name['iPhone 17e'].runtime, 'iOS 27.3')
        self.assertEqual([name for name, _ in by_name['iPhone 17e'].apps], ['Portal2'])
        self.assertGreaterEqual(by_name['iPhone 17e'].dead_bytes, 32 * 1024)
        self.assertGreaterEqual(by_name['iPhone 17e'].size, by_name['iPhone 17e'].app_bytes + 32 * 1024)
        self.assertTrue(by_name['iPad (A16)'].booted)
        self.assertEqual(by_name['P2 iPad'].project, 'Portal 2')
        self.assertEqual(simulator_totals(rows)[XCODE_DEFAULT]['count'], 2)
        self.assertGreater(project_simulator_bytes(rows, ProjectAnalysis('k', 'Portal 2', '/p', project_id='p2')), 0)
        self.assertEqual(project_simulator_bytes(rows, ProjectAnalysis('k', 'Other', '/o', project_id='x')), 0)
        self.assertIn('Adopt', simulator_call(by_name['Scratch']))
        self.assertIn('In use', simulator_call(by_name['iPad (A16)']))
        self.assertEqual(simulator_call(by_name['P2 iPad']), '')
        with patch('build_manager.bulk_cleanup.NOTABLE_BYTES', 1):
            self.assertIn('Erase it', simulator_call(by_name['iPhone 17e']))
            self.assertIn('Portal2', simulator_call(by_name['iPhone 17e']))
        # Small Xcode defaults are not worth a row; unowned, recorded and booted ones always are.
        self.assertEqual({row.name for row in notable_simulators(rows)}, {'P2 iPad', 'Scratch', 'iPad (A16)'})
        self.assertIsNone(analyze_simulators(self.root / 'missing', records=[]))

    def test_headless_module_imports_no_qt(self):
        import subprocess
        import sys
        code = ('import sys, build_manager.bulk_cleanup; '
                'sys.exit(any(name.startswith("PySide6") for name in sys.modules))')
        self.assertEqual(subprocess.run([sys.executable, '-c', code], cwd=(Path(__file__).resolve().parents[1] / 'src')).returncode, 0)


if __name__ == '__main__':
    unittest.main()
