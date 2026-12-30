# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Exercise enrolled command scratch through real CLI preparations, leases and receipts."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from build_manager import command_storage
from build_manager.bridge import ProjectBridge
from build_manager.models import Plan
from build_manager.cli import main
from build_manager.locking import operation_lock_path, workspace_lock
from build_manager.registry import Registry, read_project_descriptor
from build_manager.retention import set_workflow_hold


class CommandStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name).resolve()
        self.root = folder / 'example project'
        self.root.mkdir()
        # Never sweep this Mac's own temp folder or Xcode cache from a test.
        for target, name in (('build_manager.instruments_scratch.default_root', 'user-temp'),
                             ('build_manager.xcode_derived_data.default_root', 'DerivedData')):
            (folder / name).mkdir()
            isolated = patch(target, return_value=folder / name)
            isolated.start()
            self.addCleanup(isolated.stop)
        self.registry = Registry(folder / 'private')
        self.number = 0
        self.descriptor = self.root / 'build-project.json'
        step = dict(id='compile', effect='build', artifacts=['product.zip'],
                    argv=[sys.executable, '-B', '-c', """
from pathlib import Path
out = Path(r'{output}')
for directory in [Path('build/example'), out.parent / 'mobile-project-123']:
    directory.mkdir(parents=True)
    (directory / 'scratch').write_text('generated')
(out / 'product.zip').write_bytes(b'package')
"""])
        self.data = dict(schema=1, adapter_api=1, project_id='fixture.storage', name='Example',
                         results='tmp/test-results/build-manager',
                         commands=dict(source=[], operations={'Build': [step]}),
                         command_storage=dict(generated={'Build': ['source/build/example', 'mobile-project-*']}))
        # Presets are saved in the registration, never declared by the project.
        self.presets = {'native': dict(goal='advanced', operation='Build', platform='host', backend='Local')}
        self.descriptor.write_text(json.dumps(self.data))
        self.key = self.cli('add', self.root)['registration']
        self.bridge = ProjectBridge(self.registry, self.key)

    def cli(self, *argv, code=0):
        if argv and argv[0] in ('start', 'plan') and '--preset' in argv:
            for name, choices in self.presets.items():
                self.registry.save_preset(self.key, name, choices)
        stream = StringIO()
        with redirect_stdout(stream):
            status = main(['--registry', str(self.registry.directory), *map(str, argv)])
        row = json.loads(stream.getvalue().splitlines()[-1])
        self.assertEqual(status, code, row)
        return row

    def start(self):
        self.number += 1
        output = self.root / 'tmp/test-results' / f'proof-{self.number}'
        result = self.cli('start', '--project', self.key, '--preset', 'native', '--output', output)
        plan = json.loads((output / 'plan.json').read_text())
        maintenance = json.loads((output / 'storage-maintenance.json').read_text())
        self.assertEqual(maintenance, result['storage_maintenance'])
        self.assertEqual(maintenance['status'], 'passed', maintenance)
        return Path(plan['workspace']), output, maintenance

    def age(self):
        return patch('build_manager.command_storage.time.time_ns', return_value=time.time_ns() + 2 * 86400 * 10**9)

    def test_cli_post_release_default_age_count_and_read_only_inventory(self):
        first, out, _ = self.start()
        kept = [self.start()[0] for _ in range(3)]
        self.assertTrue((first / 'source/build/example/scratch').is_file())
        with self.age():
            inventory = self.cli('storage')['entries']
            old = [row for row in inventory if Path(row['path']).is_relative_to(first)]
            self.assertEqual(len(old), 2)
            self.assertTrue(all(not row['protected'] for row in old))
            self.assertTrue(all((first / name).is_dir() for name in ['source/build/example', 'mobile-project-123']))
            self.assertIn('exact generated directory', self.cli('storage', '--delete', 'Command scratch=old',
                                                                '--confirm', code=1)['error']['message'])
            # Retry on the newest saved run. Its exact receipt lives outside the prepared-workspace root.
            newest = self.root / 'tmp/test-results/proof-4'
            receipt = self.cli('resume', newest)['storage_maintenance']
        self.assertEqual(receipt['status'], 'passed', receipt)
        self.assertCountEqual(receipt['removed'], [str(first / name) for name in
                                                     ['source/build/example', 'mobile-project-123']])
        self.assertTrue(all((p / 'source/build/example/scratch').is_file() for p in kept))
        self.assertEqual((first / 'artifacts/product.zip').read_bytes(), b'package')
        self.assertEqual((out / 'artifacts/compile-0.zip').read_bytes(), b'package')
        self.assertTrue(all((out / name).is_file() for name in ['plan.json', 'result.json', 'compile.log']))
        self.assertFalse(any(Path(row['path']).is_relative_to(first) for row in self.cli('storage')['entries']))

    def test_earlier_result_root_workspaces_stay_listed_and_removable_after_a_layout_move(self):
        first = self.start()[0]
        for _ in range(3):
            self.start()
        earlier = self.bridge.results_directory
        self.data.update(results='tmp/build-manager/runs', legacy_results=['tmp/test-results/build-manager'])
        self.descriptor.write_text(json.dumps(self.data))
        # Storage accepts the changed descriptor without trusting it again.
        selected = first / 'source/build/example'
        with self.age():
            row = next(row for row in self.cli('storage')['entries'] if row['path'] == str(selected))
            self.assertEqual(row['name'], earlier.relative_to(self.root).as_posix() + '/'
                             + selected.relative_to(earlier).as_posix())
            result = self.cli('storage', '--delete', row['group'] + '=' + row['name'], '--confirm')
        self.assertEqual(result['removed'], [str(selected)])
        self.assertTrue((first / 'mobile-project-123').is_dir())
        self.assertTrue((first / 'artifacts/product.zip').is_file())

    def test_confirmed_menu_selection_deletes_only_the_named_cache(self):
        workspace, output, _ = self.start()
        for _ in range(3):
            self.start()
        from build_manager import storage_cleanup
        from build_manager.storage_inventory import normalize, read_owned_inventory

        selected = workspace / 'source/build/example'
        other = workspace / 'mobile-project-123'
        with self.age():
            row = next(row for row in self.cli('storage')['entries'] if row['path'] == str(selected))
            selection = row['group'] + '=' + row['name']
            with workspace_lock(operation_lock_path(workspace)):
                blocked = self.cli('storage', '--delete', selection, '--confirm')
                self.assertFalse(blocked['removed'])
                self.assertTrue(blocked['skipped'])
            snapshot = normalize(*read_owned_inventory(self.bridge))
            caches = [row for row in snapshot['rows'] if Path(row['path']) in {selected, other}]
            preview = storage_cleanup.prepare_preview(self.bridge, caches, 'caches')
            with patch.object(storage_cleanup, '_current', wraps=storage_cleanup._current) as refresh:
                result = storage_cleanup.execute(self.bridge, preview)
            self.assertEqual(refresh.call_count, 1)
        self.assertCountEqual(result['removed'], [str(selected), str(other)])
        self.assertFalse(selected.exists())
        self.assertTrue((workspace / 'artifacts/product.zip').is_file())
        self.assertEqual((output / 'artifacts/compile-0.zip').read_bytes(), b'package')

    def test_leases_holds_artifacts_and_foreign_evidence_protect_older_runs(self):
        # A fresh registration uses its own explicitly configured zero count/age.
        self.data['command_storage'].update(keep=0, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        legacy = self.bridge.results_directory / ('prepared-' + '1' * 32)
        legacy.mkdir(parents=True)
        loose = self.root / 'tmp/test-results/unrelated.log'
        loose.write_text('separate evidence')
        with self.subTest('nested pin'):
            pinned, _, _ = self.start()
            (pinned / 'source/build/example/.keep').touch()
        held, _, _ = self.start()
        set_workflow_hold(held / 'mobile-project-123', 'pending-review')
        active, active_output, _ = self.start()
        with workspace_lock(operation_lock_path(active)):
            foreign, _, res = self.start()
            self.assertIn(str(active), [s['workspace'] for s in res['skipped']])
            (foreign / 'source/build/example/supervisor.lock').touch()
            damaged, out, _ = self.start()
            (out / 'artifacts/compile-0.zip').write_bytes(b'changed')
            pending, pending_output, _ = self.start()
            report = json.loads((pending_output / 'result.json').read_text())
            report.update(holds=[], status='awaiting_review')
            (pending_output / 'result.json').write_text(json.dumps(report))
            with workspace_lock(active_output / 'supervisor.lock'):
                current, _, res = self.start()
            self.assertFalse(res['removed'], res)
            for path in [pinned, held, active, foreign, damaged, pending, current]:
                self.assertTrue((path / 'source/build/example/scratch').is_file())
            rows = self.cli('storage')['entries']
            for path in [pinned, held, active, foreign, damaged, pending, legacy]:
                row = next(r for r in rows if r['path'] == str(path))
                self.assertTrue(row['protected'])
        self.assertEqual(loose.read_text(), 'separate evidence')

    def test_packages_removed_by_bulky_cleanup_leave_scratch_removable(self):
        self.data['command_storage'].update(keep=0, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        dropped, dropped_output, _ = self.start()
        # Delete bulky files keeps the run records and removes the retained package.
        (dropped_output / 'artifacts/compile-0.zip').unlink()
        changed, changed_output, receipt = self.start()
        self.assertIn(str(dropped / 'source/build/example'), receipt['removed'])
        self.assertTrue(all((dropped_output / name).is_file() for name in ['plan.json', 'result.json']))
        # A workspace original that no longer matches still protects its scratch.
        (changed_output / 'artifacts/compile-0.zip').unlink()
        (changed / 'artifacts/product.zip').write_bytes(b'changed')
        rows = [r for r in self.cli('storage')['entries'] if Path(r['path']).is_relative_to(changed)]
        self.assertTrue(rows)
        self.assertTrue(all('missing or changed' in r['protected'] for r in rows), rows)
        _, _, receipt = self.start()
        self.assertTrue((changed / 'source/build/example/scratch').is_file())

    def test_maintenance_accepts_a_plan_authorized_after_preparation(self):
        # The CLI and GUI rewrite the prepared plan as it starts, which changes its identity.
        self.registry.trust(self.key)
        self.number += 1
        output = self.root / 'tmp/test-results' / f'proof-{self.number}'
        result = self.cli('start', '--project', self.key, '--preset', 'native', '--output', output,
                          '--authorize-deliveries', '--confirm')
        self.assertEqual(result['storage_maintenance']['status'], 'passed', result['storage_maintenance'])
        plan = Plan.load(output / 'plan.json')
        receipt = json.loads((Path(plan.workspace).parent / ('.' + Path(plan.workspace).name
                                                             + '.command-storage.json')).read_text())
        self.assertIn(plan.identity, receipt['started_identities'])
        self.assertNotEqual(plan.identity, receipt['plan_identity'])

    def test_a_receipt_from_before_started_identities_is_matched_by_its_exact_hash(self):
        from dataclasses import replace
        from build_manager import Phase
        from build_manager.command_storage import _prepared_as
        from build_manager.workflows import authorize_deliveries
        upload = Phase('upload-testflight', ('python', 'upload.py'), str(self.root), effect='upload', provider='testflight')
        build = Phase('build', ('python', 'build.py'), str(self.root), effect='build')
        prepared = Plan('Example', 'Deliver', {}, (build, upload), str(self.root / 'workspace'))
        started = authorize_deliveries(prepared)
        self.assertTrue(_prepared_as(started, dict(plan_identity=prepared.identity)))
        other = replace(prepared, phases=(build, replace(upload, argv=('python', 'other.py'))))
        self.assertFalse(_prepared_as(authorize_deliveries(other), dict(plan_identity=prepared.identity)))
        # A receipt that lists its started identities is never guessed at.
        self.assertFalse(_prepared_as(started, dict(plan_identity=prepared.identity, started_identities=[])))

    def test_completed_retention_keeps_latest_payload_and_compact_history(self):
        self.data['command_storage'].update(keep_completed=2, max_completed_bytes=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        old, output, _ = self.start()
        newest, newest_output, result = self.start()
        self.assertFalse((old / 'source').exists())
        self.assertFalse((old / 'artifacts').exists())
        self.assertFalse((output / 'artifacts').exists())
        self.assertIn(str(old / 'source'), result['removed'])
        self.assertTrue(all((output / name).is_file() for name in ('plan.json', 'result.json', 'compile.log')))
        self.assertTrue(json.loads((output / 'result.json').read_text())['retirement'])
        self.assertTrue((newest / 'source/build/example/scratch').is_file())
        self.assertTrue((newest_output / 'artifacts/compile-0.zip').is_file())

    def test_retention_preview_lists_and_apply_removes_only_on_confirmation(self):
        self.registry.trust(self.key)
        old, output, _ = self.start()
        newest, _, _ = self.start()
        never_run = Path(self.bridge.make_plan('Build', 'host', 'Local').workspace)
        self.data['command_storage'].update(keep_completed=1)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        preview = self.cli('storage', '--project', self.key, '--retention')
        self.assertEqual(preview['status'], 'preview')
        rows = {row['workspace']: row for row in preview['entries']}
        self.assertEqual(rows[old.name]['action'], 'compact')
        self.assertGreater(rows[old.name]['bytes'], 0)
        self.assertEqual(rows[never_run.name]['action'], 'keep')
        self.assertNotIn(newest.name, rows)
        self.assertTrue((old / 'source').exists())  # a preview changes nothing
        self.cli('storage', '--project', self.key, '--retention', '--apply', code=1)
        self.assertTrue((old / 'source').exists())
        applied = self.cli('storage', '--project', self.key, '--retention', '--apply', '--confirm')
        self.assertEqual(applied['status'], 'passed', applied)
        self.assertFalse((old / 'source').exists())
        self.assertTrue((output / 'result.json').is_file())
        self.assertTrue((newest / 'source').exists())
        self.assertTrue(never_run.exists())

    def test_latest_retention_keeps_only_each_operations_newest_run_whatever_the_limits(self):
        self.data['command_storage'].update(keep=2, age_days=1, keep_completed=2)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        old, output, _ = self.start()
        newest, newest_output, _ = self.start()
        # Both runs are within the project's count and age, so its own retention keeps them.
        plain = self.cli('storage', '--project', self.key, '--retention')
        self.assertNotIn(old.name, {row['workspace'] for row in plain['entries'] if row['action'] != 'keep'})
        latest = self.cli('storage', '--project', self.key, '--retention', '--latest')
        rows = {row['workspace']: row for row in latest['entries']}
        self.assertEqual(rows[old.name]['action'], 'compact')
        self.assertEqual(rows[old.name]['path'], str(old))
        self.assertNotIn(newest.name, rows)
        self.assertTrue((old / 'source').exists())  # a preview changes nothing
        self.cli('storage', '--project', self.key, '--latest', code=2)
        applied = self.cli('storage', '--project', self.key, '--retention', '--latest', '--apply', '--confirm')
        self.assertEqual(applied['status'], 'passed', applied)
        self.assertFalse((old / 'source').exists())
        self.assertTrue((output / 'result.json').is_file())
        self.assertTrue((newest / 'source/build/example/scratch').is_file())
        self.assertTrue((newest_output / 'artifacts/compile-0.zip').is_file())
        # The project's own limits are unchanged for the sweep after the next run.
        self.assertEqual(json.loads(self.descriptor.read_text())['command_storage']['keep_completed'], 2)

    def test_a_plan_under_the_free_space_floor_applies_retention_then_refuses(self):
        self.registry.trust(self.key)
        with patch('build_manager.disk_guard.floor_bytes', return_value=100 * 10**9), \
                patch('build_manager.disk_guard.free_bytes', return_value=10**9), \
                patch('build_manager.command_storage.sweep', wraps=__import__(
                    'build_manager.command_storage', fromlist=['sweep']).sweep) as sweep:
            with self.assertRaisesRegex(ValueError, 'floor before a source capture is 100 GB'):
                ProjectBridge(self.registry, self.key).make_plan('Build', 'host', 'Local')
        self.assertEqual(sweep.call_count, 1)
        self.assertEqual(list(self.bridge.results_directory.glob('prepared-*')), [])

    def test_a_retired_run_without_holds_no_longer_keeps_its_workspace(self):
        workspace = Path(self.temp.name).resolve() / 'prepared-retired'
        run = Path(self.temp.name).resolve() / 'run'
        runs = {workspace: [(run, dict(status='unknown', holds=[], retirement=dict(at='now')))]}
        self.assertEqual(command_storage._run_need(workspace, runs), '')
        runs[workspace][0][1]['holds'] = [str(workspace)]
        self.assertIn('still needs', command_storage._run_need(workspace, runs))
        runs[workspace] = [(run, dict(status='unknown', holds=[]))]
        self.assertIn('still needs', command_storage._run_need(workspace, runs))

    def test_a_workspace_whose_only_run_was_retired_is_due_without_the_grace(self):
        self.data['command_storage'].update(keep=0, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        bridge = ProjectBridge(self.registry, self.key)
        workspace = Path(bridge.make_plan('Build', 'host', 'Local').workspace)
        run = bridge.results_directory / 'stuck'
        run.mkdir(parents=True)
        (run / 'plan.json').write_text(json.dumps(dict(workspace=str(workspace))))
        report = dict(status='unknown', holds=[])
        with patch('build_manager.command_storage.load_run', return_value=(None, report)):
            self.assertNotIn(workspace, command_storage._unfinished(bridge, bridge.results_directory)[1])
            report['retirement'] = dict(at='now')
            self.assertIn(workspace, command_storage._unfinished(bridge, bridge.results_directory)[1])

    def test_packages_in_subfolders_still_let_completed_runs_compact(self):
        step = self.data['commands']['operations']['Build'][0]
        step['artifacts'] = ['development/product.ipa', 'report.json']
        step['argv'] = [sys.executable, '-B', '-c', """
from pathlib import Path
out = Path(r'{output}')
(out / 'development').mkdir(parents=True)
(out / 'development/product.ipa').write_bytes(b'package')
(out / 'report.json').write_text('{}')
"""]
        self.data['command_storage'] = dict(generated={'Build': ['source/build/example']}, keep_completed=1)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        old, output, _ = self.start()
        newest, _, result = self.start()
        self.assertEqual(result['skipped'], [])
        self.assertFalse((old / 'artifacts').exists())
        self.assertTrue((newest / 'artifacts/development/product.ipa').is_file())
        # A file nobody recorded still keeps a run's payload.
        third, _, _ = self.start()
        (third / 'artifacts/development/stray.bin').write_bytes(b'unknown')
        _, _, result = self.start()
        self.assertTrue(any('outside the saved run inventory' in row['reason'] for row in result['skipped']), result)
        self.assertTrue((third / 'artifacts/development/stray.bin').is_file())

    def test_a_released_hold_record_does_not_keep_a_completed_payload(self):
        from build_manager import retention
        step = self.data['commands']['operations']['Build'][0]
        step['artifacts'] = ['development/product.ipa']
        step['argv'] = [sys.executable, '-B', '-c', """
from pathlib import Path
out = Path(r'{output}')
(out / 'development').mkdir(parents=True)
(out / 'development/product.ipa').write_bytes(b'package')
"""]
        self.data['command_storage'] = dict(generated={'Build': ['source/build/example']}, keep_completed=1)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        old, _, _ = self.start()
        # A device install held the package folder, then released it: the record stays, empty.
        retention.set_workflow_hold(old / 'artifacts/development', 'install', days=1)
        retention.release_workflow_hold(old / 'artifacts/development', 'install')
        self.assertTrue((old / 'artifacts/.development.manager-holds.json').is_file())
        newest, _, result = self.start()
        self.assertEqual(result['skipped'], [])
        self.assertFalse((old / 'artifacts').exists())
        # A live hold still keeps it, and so does a record for something the run never saved.
        retention.set_workflow_hold(newest / 'artifacts/development', 'install', days=1)
        third, _, result = self.start()
        self.assertTrue((newest / 'artifacts/development/product.ipa').is_file())
        (third / 'artifacts/.stray.manager-holds.json').write_text(json.dumps(dict(schema=1, values=dict(leases={}))))
        _, _, result = self.start()
        self.assertTrue(any('outside the saved run inventory' in row['reason'] for row in result['skipped']), result)
        self.assertTrue((third / 'artifacts/development/product.ipa').is_file())

    def test_a_generated_folder_declared_after_enrollment_is_left_alone(self):
        self.registry.trust(self.key)
        old, _, _ = self.start()
        # The descriptor later declares another generated folder that the old workspace holds.
        (old / 'source/build/later').mkdir(parents=True)
        (old / 'source/build/later/keep').write_text('never enrolled')
        self.data['command_storage']['generated']['Build'].append('source/build/later')
        self.data['command_storage'].update(keep=1, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        bridge = ProjectBridge(self.registry, self.key)
        receipt = command_storage._read(bridge, old)
        targets = command_storage._completed_targets(bridge, old, receipt)
        self.assertEqual(sorted(path.relative_to(old).as_posix() for path in targets),
                         sorted(receipt['directories']))
        # A recorded folder replaced since its run still keeps the workspace.
        name = next(iter(receipt['directories']))
        shutil.rmtree(old / name)
        (old / name).mkdir()
        with self.assertRaisesRegex(ValueError, 'new or was replaced'):
            command_storage._completed_targets(bridge, old, command_storage._read(bridge, old))

    @unittest.skipIf(os.name == 'nt', 'POSIX removal unlinks a link without following it')
    def test_links_inside_the_workspace_are_unlinked_but_links_out_of_it_keep_the_scratch(self):
        workspace = Path(self.temp.name).resolve() / 'prepared-links'
        generated, other = workspace / 'source/work/android', workspace / 'source/work/ios/ffmpeg'
        generated.mkdir(parents=True)
        other.mkdir(parents=True)
        (generated / 'video').symlink_to(other)
        with self.assertRaisesRegex(ValueError, 'redirected'):
            command_storage._foreign_tree(generated)
        command_storage._foreign_tree(generated, owner=workspace)
        (generated / 'video').unlink()
        (generated / 'video').symlink_to(Path(self.temp.name))
        with self.assertRaisesRegex(ValueError, 'redirected'):
            command_storage._foreign_tree(generated, owner=workspace)

    def test_device_delivery_receipts_do_not_block_retention(self):
        # Install receipts live in the workspace's receipts/ folder, beside its artifacts.
        # Delivered runs must still enroll and compact instead of failing their sweep.
        fake = Path(self.temp.name) / 'fake-manager/build_manager'
        fake.mkdir(parents=True)
        (fake / '__init__.py').write_text('')
        (fake / 'device_install.py').write_text(
            "import sys\nfrom pathlib import Path\nargs = sys.argv[1:]\n"
            "if args[0] == 'install':\n"
            "    receipt = Path(args[args.index('--receipt') + 1])\n"
            "    receipt.parent.mkdir(exist_ok=True)\n"
            "    receipt.write_text('{\"status\": \"installed\"}')\n")
        (self.root / 'build-tests.json').write_text(json.dumps(dict(schema=1, suites=[
            dict(id='unit', groups=['host'], directory='tests')])))
        self.data['commands']['source'] = ['build-tests.json']
        self.data.update(test_route=dict(
            group='host', runner=['-m', 'build_manager.reporting', '--start', '{directory}', '--pattern', 'test_*.py'],
            report_args=['--suite', '{suite}', '--output', '{junit}'], interpreters={'project': '@manager'}))
        self.data.update(journey=dict(destinations={'phones': dict(
            provider='ios-device', build='Build', artifact='product.zip', bundle_id='org.example.app')}))
        self.presets['deliver'] = dict(goal='deliver', selected_platforms=[],
                                         selected_destinations=['phones'])
        self.data['command_storage'].update(keep_completed=1, max_completed_bytes=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        devices = 'devices.ios=' + json.dumps(['00008160-001E79182260000A'])
        runs = []
        with patch('build_manager.command_journey.MANAGER_SOURCE', fake.parent):
            for number in range(2):
                output = self.root / 'tmp/test-results' / f'deliver-{number}'
                self.cli('start', '--project', self.key, '--preset', 'deliver', '--run-value', devices,
                         '--output', output, '--confirm')
                maintenance = json.loads((output / 'storage-maintenance.json').read_text())
                self.assertEqual(maintenance['status'], 'passed', maintenance)
                runs.append((Path(json.loads((output / 'plan.json').read_text())['workspace']), output))
        (old, old_output), (newest, _) = runs
        self.assertIn(str(old / 'artifacts'), maintenance['removed'])
        self.assertFalse((old_output / 'artifacts').exists())
        self.assertTrue((old / 'receipts').is_dir())
        self.assertTrue((newest / 'artifacts/product.zip').is_file())
        # The journey enrolls the scratch of the build operation it ran.
        receipt = json.loads((newest.parent / ('.' + newest.name + '.command-storage.json')).read_text())
        self.assertEqual(receipt['operations'], ['Build'])
        self.assertEqual(set(receipt['directories']), {'source/build/example', 'mobile-project-123'})

    def test_completed_retention_respects_pins_and_keeps_the_configured_count(self):
        self.data['command_storage'].update(keep_completed=2)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        pinned, _, _ = self.start()
        (pinned / 'source/.keep').touch()
        oldest, old_output, _ = self.start()
        previous, _, _ = self.start()
        latest, _, result = self.start()
        self.assertTrue((pinned / 'source/.keep').is_file())
        self.assertFalse((oldest / 'source').exists())
        self.assertIn(str(old_output / 'artifacts'), result['removed'])
        self.assertTrue(all((path / 'source').is_dir() for path in (previous, latest)))

    def test_completed_retention_set_later_compacts_runs_enrolled_before_it(self):
        self.registry.trust(self.key)
        oldest, old_output, _ = self.start()
        previous, _, _ = self.start()
        self.data['command_storage'].update(keep_completed=1)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        latest, _, result = self.start()
        self.assertFalse((oldest / 'source').exists())
        self.assertFalse((previous / 'source').exists())
        self.assertIn(str(old_output / 'artifacts'), result['removed'])
        self.assertTrue((latest / 'source').is_dir())

    def test_bad_identity_replaced_directory_and_redirects_refused(self):
        workspace, out, _ = self.start()
        report = json.loads((out / 'result.json').read_text())
        request = dict(output=str(out), workspace=str(workspace), plan_identity=report['plan_identity'])
        with self.assertRaisesRegex(ValueError, 'identity'):
            self.bridge.call('run_storage_maintenance', run=dict(request, plan_identity='0' * 64))
        with self.assertRaisesRegex(ValueError, 'Foreign command workspace'):
            self.bridge.call('run_storage_maintenance', run=dict(request, workspace=str(out)))
        sibling = self.root.parent / 'elsewhere'
        sibling.mkdir()
        with self.assertRaisesRegex(ValueError, 'originating checkout'):
            self.bridge.call('run_storage_maintenance', run=dict(request, output=str(sibling)))
        self.assertFalse(list(sibling.iterdir()))
        old = workspace / 'source/build/example'
        old.rename(old.with_name('replaced'))
        old.mkdir()
        (old / 'foreign').touch()
        self.assertTrue(any('replaced' in r['protected'] for r in self.cli('storage')['entries']))
        old.rename(old.with_name('foreign'))
        try:
            old.symlink_to(sibling, target_is_directory=True)
        except OSError:
            self.skipTest('Host cannot create symlinks.')
        self.assertTrue(any('Linked' in r['protected'] for r in self.cli('storage')['entries']))
        with self.assertRaises(ValueError):
            self.bridge.call('run_storage_maintenance', run=request)
        self.assertTrue((old.with_name('foreign') / 'foreign').is_file())

    def test_gradle_interpreter_leaf_links_only_unlink_entries_in_enrolled_scratch(self):
        self.data['command_storage'].update(keep=1, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        workspace, output, _ = self.start()
        external = self.root.parent / 'interpreter'
        external.write_bytes(b'disposable interpreter fixture')
        original = external.stat()
        scratch = workspace / 'source/build/example'
        bin_dir = scratch / 'android/gradle/app/build/python/env/debug/bin'
        bin_dir.mkdir(parents=True)
        try:
            (bin_dir / 'python3.12').symlink_to(external)
            for name in ['python', 'python3']:
                (bin_dir / name).symlink_to('python3.12')
        except OSError:
            self.skipTest('Host cannot create symlinks.')
        # A directory link protects the whole tree. A dangling link redirects nothing on
        # POSIX, where removal unlinks it; Windows cannot tell a broken directory link apart.
        directory_link = bin_dir / 'external-directory'
        directory_link.symlink_to(external.parent, target_is_directory=True)
        self.assertTrue(any('redirected' in r['protected'] for r in self.cli('storage')['entries']))
        directory_link.unlink()
        broken = bin_dir / 'broken'
        broken.symlink_to(self.root.parent / 'absent-source')
        protected = any(r['path'] == str(workspace) and r['protected'] for r in self.cli('storage')['entries'])
        self.assertEqual(protected, os.name == 'nt')
        if os.name == 'nt':
            broken.unlink()
        with workspace_lock(scratch.parent / ('.' + scratch.name + '.retention.lock')):
            _, _, busy = self.start()
            self.assertTrue(any(s['workspace'] == str(workspace) for s in busy['skipped']))
        _, _, receipt = self.start()
        self.assertIn(str(scratch), receipt['removed'])
        self.assertFalse(scratch.exists())
        self.assertEqual((output / 'artifacts/compile-0.zip').read_bytes(), b'package')
        self.assertTrue(os.path.samestat(original, external.stat()))
        self.assertEqual((original.st_mode, original.st_mtime_ns), (external.stat().st_mode, external.stat().st_mtime_ns))
        self.assertEqual(external.read_bytes(), b'disposable interpreter fixture')

    def entry(self, path):
        return next(row for row in self.cli('storage')['entries'] if row['path'] == str(path))

    def test_a_busy_day_keeps_twice_the_count_of_completed_scratch(self):
        self.data['command_storage'].update(keep=1, age_days=1)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        workspaces = [self.start()[0] for _ in range(4)]
        # All four ran today: the newest stays by count, the next by the age window.
        for path in workspaces[:2]:
            self.assertFalse((path / 'source/build/example').exists(), path)
        for path in workspaces[2:]:
            self.assertTrue((path / 'source/build/example/scratch').is_file(), path)

    def test_the_count_keeps_no_unfinished_preparation_idle_for_days(self):
        self.registry.trust(self.key)
        bridge = ProjectBridge(self.registry, self.key)
        abandoned = Path(bridge.make_plan('Build', 'host', 'Local').workspace)  # prepared, never run
        self.assertIn('kept by count or age', self.entry(abandoned)['protected'])
        with self.age():
            self.assertIn('kept by count or age', self.entry(abandoned)['protected'])
        later = time.time_ns() + 4 * 86400 * 10**9
        with patch('build_manager.command_storage.time.time_ns', return_value=later):
            self.assertEqual(self.entry(abandoned)['protected'], '')

    def delete(self, row):
        return self.cli('storage', '--delete', row['group'] + '=' + row['name'], '--confirm')

    def test_stale_unfinished_and_receiptless_workspaces_are_removed_whole(self):
        failing = dict(id='compile', effect='build', artifacts=['product.zip'],
                       argv=[sys.executable, '-B', '-c', 'raise SystemExit(3)'])
        self.data['commands']['operations']['Fail'] = [failing]
        self.presets['broken'] = dict(goal='advanced', operation='Fail', platform='host', backend='Local')
        self.data['command_storage'].update(keep=0, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        bridge = ProjectBridge(self.registry, self.key)
        reviewed = Path(bridge.make_plan('Build', 'host', 'Local').workspace)  # prepared, never run
        failed_output = bridge.results_directory / 'failed-run'
        self.cli('start', '--project', self.key, '--preset', 'broken', '--output', failed_output, code=1)
        failed = Path(json.loads((failed_output / 'plan.json').read_text())['workspace'])
        legacy = bridge.results_directory / ('prepared-' + '1' * 32)
        (legacy / 'source').mkdir(parents=True)
        (legacy / 'source/big').write_bytes(b'legacy build')
        held = Path(bridge.make_plan('Build', 'host', 'Local').workspace)
        set_workflow_hold(held, 'pending-review')
        pinned = Path(bridge.make_plan('Build', 'host', 'Local').workspace)
        (pinned / '.keep').touch()
        busy = Path(bridge.make_plan('Build', 'host', 'Local').workspace)
        for path in (reviewed, legacy):
            self.assertIn('kept by count or age', self.entry(path)['protected'])
        # A run that ended needs no grace: its workspace goes as soon as the count stops keeping it.
        self.assertEqual(self.entry(failed)['protected'], '')
        with patch('build_manager.retention.time.time', return_value=time.time() + 2 * 86400), self.age():
            self.assertIn('Retained for workflow review', self.entry(held)['protected'])
            self.assertEqual(self.entry(pinned)['protected'], 'Pinned by .keep')
            with workspace_lock(operation_lock_path(busy)):
                self.assertEqual(self.entry(busy)['protected'], 'In use by a run.')
                rows = [self.entry(path) for path in (reviewed, failed, legacy)]
                self.assertEqual([row['protected'] for row in rows], ['', '', ''])
                self.assertEqual([row['name'] for row in rows], [path.name for path in (reviewed, failed, legacy)])
                selections = [f"{row['group']}={row['name']}" for row in rows] + [f'Command scratch={busy.name}']
                result = self.cli('storage', *[part for value in selections for part in ('--delete', value)],
                                  '--confirm')
        self.assertCountEqual(result['removed'], [str(reviewed), str(failed), str(legacy)])
        self.assertEqual(len(result['skipped']), 1, result)
        self.assertTrue(busy.is_dir())
        for path in (reviewed, failed, legacy):
            self.assertFalse(path.exists())
        self.assertFalse((reviewed.parent / ('.' + reviewed.name + '.command-storage.json')).exists())
        # The failed run keeps its record but can no longer continue without its workspace.
        report = json.loads((failed_output / 'result.json').read_text())
        self.assertTrue(report['retirement'])
        self.assertTrue((failed_output / 'plan.json').is_file())
        self.assertTrue(pinned.is_dir())
        self.assertTrue(held.is_dir())

    @unittest.skipUnless(shutil.which('git'), 'Git is required for clone checks')
    def test_dependency_clones_in_a_workspace_follow_the_clone_check(self):
        from test_test_storage import dependency_clone
        self.data['command_storage'].update(keep=0, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        runs = ProjectBridge(self.registry, self.key).results_directory
        pushed, local = (runs / ('prepared-' + digit * 32) for digit in '12')
        dependency_clone(pushed / 'source/tmp/build/deps/gl4es')
        dependency_clone(local / 'source/tmp/build/deps/gl4es', local_commit=True)
        with self.age():
            self.assertEqual(self.entry(pushed)['protected'], '')
            # The inventory applies removal's own tree check, so it never offers what removal refuses.
            self.assertIn('not on its remote', self.entry(local)['protected'])
            result = self.cli('storage', '--delete', 'Command scratch=' + pushed.name,
                              '--delete', 'Command scratch=' + local.name, '--confirm')
        self.assertEqual(result['removed'], [str(pushed)])
        self.assertFalse(pushed.exists())
        self.assertTrue((local / 'source/tmp/build/deps/gl4es/local.c').is_file())

    def test_open_saved_run_keeps_its_unfinished_workspace(self):
        self.data['command_storage'].update(keep=0, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        output = self.bridge.results_directory / 'open-run'
        self.cli('start', '--project', self.key, '--preset', 'native', '--output', output)
        workspace = Path(json.loads((output / 'plan.json').read_text())['workspace'])
        receipt = workspace.parent / ('.' + workspace.name + '.command-storage.json')
        data = json.loads(receipt.read_text())
        for key in ('output', 'output_id', 'directories', 'used_ns'):
            data.pop(key, None)
        receipt.write_text(json.dumps(data))  # as if enrollment never happened
        report = json.loads((output / 'result.json').read_text())
        report.update(status='awaiting_review', holds=[])
        (output / 'result.json').write_text(json.dumps(report))
        with self.age():
            self.assertIn('still needs this workspace', self.entry(workspace)['protected'])

    def test_run_that_pauses_for_review_during_removal_keeps_its_workspace(self):
        import build_manager.command_storage as command_storage
        self.data['command_storage'].update(keep=0, age_days=0)
        self.descriptor.write_text(json.dumps(self.data))
        self.registry.trust(self.key)
        output = self.bridge.results_directory / 'paused-run'
        self.cli('start', '--project', self.key, '--preset', 'native', '--output', output)
        workspace = Path(json.loads((output / 'plan.json').read_text())['workspace'])
        receipt = workspace.parent / ('.' + workspace.name + '.command-storage.json')
        data = json.loads(receipt.read_text())
        for key in ('output', 'output_id', 'directories', 'used_ns'):
            data.pop(key, None)
        receipt.write_text(json.dumps(data))
        record = output / 'result.json'
        report = json.loads(record.read_text())
        report.update(status='failed', holds=[])
        record.write_text(json.dumps(report))
        original, calls = command_storage._runs_using, []

        def runs_using(project, workspaces):
            calls.append(list(workspaces))
            if len(calls) == 2:  # the check before the locks passed; the run pauses before the one under them
                record.write_text(json.dumps(dict(report, status='awaiting_review')))
            return original(project, workspaces)
        with self.age():
            row = self.entry(workspace)
            self.assertEqual(row['protected'], '')
            with patch.object(command_storage, '_runs_using', runs_using):
                result = self.delete(row)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result['removed'], [])
        self.assertTrue(any('still needs this workspace' in line for line in result['skipped']), result)
        self.assertTrue(workspace.is_dir())
        self.assertNotIn('retirement', json.loads(record.read_text()))

    def test_receipts_survive_a_renumbered_volume(self):
        workspace, _, _ = self.start()
        for _ in range(3):
            self.start()
        receipt = workspace.parent / ('.' + workspace.name + '.command-storage.json')
        data = json.loads(receipt.read_text())
        shift = lambda value: [value[0] + 4, value[1]]
        data['directory_id'] = shift(data['directory_id'])
        data['output_id'] = shift(data['output_id'])
        data['directories'] = {name: shift(value) for name, value in data['directories'].items()}
        receipt.write_text(json.dumps(data))
        selected = workspace / 'source/build/example'
        with self.age():
            row = self.entry(selected)
            self.assertEqual(row['protected'], '')
            self.assertEqual(self.delete(row)['removed'], [str(selected)])
        # A replaced directory still has a new inode and stays protected.
        other = workspace / 'mobile-project-123'
        other.rename(other.with_name('moved'))
        other.mkdir()
        self.assertTrue(self.entry(workspace)['protected'])

    def test_generated_link_back_inside_the_workspace_is_never_followed(self):
        workspace, _, _ = self.start()
        for _ in range(3):
            self.start()
        declared = workspace / 'source/build/example'
        real = workspace / 'source/real-build'
        declared.rename(real)
        try:
            declared.symlink_to('../real-build', target_is_directory=True)
        except OSError:
            self.skipTest('Host cannot create symlinks.')
        other = workspace / 'mobile-project-123'
        with self.age():
            rows = [row for row in self.cli('storage')['entries'] if Path(row['path']).is_relative_to(workspace)]
            self.assertEqual([row['path'] for row in rows], [str(other)])
            self.assertEqual(rows[0]['protected'], '')
            self.assertEqual(self.delete(rows[0])['removed'], [str(other)])
        self.assertTrue(declared.is_symlink())
        self.assertTrue((real / 'scratch').is_file())

    def test_schema_opt_in_confines_scratch_to_generated_directories(self):
        for invalid in ['.', 'source', 'art*', 'artifacts/archive', 'source/../artifacts',
                        '/shared', 'dir/*', 'x*/child', '**', 'C:/out', 'a\\b']:
            with self.subTest(invalid=invalid):
                self.data['command_storage']['generated']['Build'] = [invalid]
                self.descriptor.write_text(json.dumps(self.data))
                with self.assertRaises(ValueError):
                    read_project_descriptor(self.root)
        self.data['command_storage']['generated']['Build'] = ['source/input']
        (self.root / 'input').mkdir()
        (self.root / 'input/file').touch()
        self.data['commands']['source'] = ['input']
        self.descriptor.write_text(json.dumps(self.data))
        with self.assertRaisesRegex(ValueError, 'captured source'):
            ProjectBridge(self.registry).make_plan('Build', 'host', 'Local')
        # Retention limits alone still enrol workspaces, as a project that only runs its tests needs.
        self.data['command_storage'] = {'keep_completed': 2}
        self.descriptor.write_text(json.dumps(self.data))
        limited = ProjectBridge(self.registry)
        self.assertTrue(limited.supports_action('run_storage_maintenance'))
        limited.make_plan('Build', 'host', 'Local')
        for invalid in ({}, {'generated': {}}, {'generated': {'Missing': ['out']}, 'keep_completed': 1}):
            with self.subTest(policy=invalid):
                self.data['command_storage'] = invalid
                self.descriptor.write_text(json.dumps(self.data))
                with self.assertRaisesRegex(ValueError, 'generated|retention'):
                    read_project_descriptor(self.root)
        del self.data['command_storage']
        self.descriptor.write_text(json.dumps(self.data))
        plain = ProjectBridge(self.registry)
        self.assertFalse(plain.supports_action('storage_inventory'))
        self.assertFalse(plain.supports_action('run_storage_maintenance'))
