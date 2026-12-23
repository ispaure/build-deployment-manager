# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest

from build_manager import Phase, Plan
from build_manager.locking import workspace_lock
from build_manager.history import recent_runs
from build_manager.retention import nested_clone_reason
from build_manager.test_storage import delete, inventory, run_directories


def git(*arguments, cwd):
    environment = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                       GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')
    subprocess.run(['git', *arguments], cwd=cwd, env=environment, check=True, capture_output=True)


def dependency_clone(path, *, local_commit=False, stash=False, patched=True):
    """A clone like a build's fetched dependency: pushed history, optionally patched in place."""
    upstream = path.parent / (path.name + '-upstream')
    upstream.mkdir(parents=True)
    git('init', '-q', '-b', 'main', cwd=upstream)
    (upstream / 'source.c').write_text('int main(void) { return 0; }\n')
    git('add', 'source.c', cwd=upstream)
    git('commit', '-q', '-m', 'Upstream', cwd=upstream)
    git('clone', '-q', str(upstream), str(path), cwd=path.parent)
    shutil.rmtree(upstream)
    if local_commit:
        (path / 'local.c').write_text('local work\n')
        git('add', 'local.c', cwd=path)
        git('commit', '-q', '-m', 'Local only', cwd=path)
    if stash:
        (path / 'source.c').write_text('stashed\n')
        git('stash', '-q', cwd=path)
    if patched:
        (path / 'source.c').write_text('patched by the build\n')
    return path


@unittest.skipUnless(shutil.which('git'), 'Git is required for clone checks')
class TestNestedClones(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def test_pushed_and_patched_clone_is_disposable(self):
        self.assertEqual(nested_clone_reason(dependency_clone(self.root / 'pushed') / '.git'), '')

    def test_local_commits_stashes_and_worktree_links_stay(self):
        self.assertIn('not on its remote',
                      nested_clone_reason(dependency_clone(self.root / 'local', local_commit=True) / '.git'))
        self.assertIn('stashed', nested_clone_reason(dependency_clone(self.root / 'stash', stash=True) / '.git'))
        worktree = self.root / 'worktree'
        worktree.mkdir()
        (worktree / '.git').write_text('gitdir: /elsewhere/.git/worktrees/x\n')
        self.assertEqual(nested_clone_reason(worktree / '.git'), 'Contains a linked Git worktree')
        broken = self.root / 'broken' / '.git'
        broken.mkdir(parents=True)
        self.assertIn('could not be checked', nested_clone_reason(broken))

    def test_a_pin_fetched_by_id_from_a_network_remote_is_disposable(self):
        # Builds pin a dependency with git init, git fetch --depth 1 URL REV and a detached checkout.
        upstream = self.root / 'fork'
        upstream.mkdir()
        git('init', '-q', '-b', 'main', cwd=upstream)
        (upstream / 'source.c').write_text('pinned\n')
        git('add', 'source.c', cwd=upstream)
        git('commit', '-q', '-m', 'Pinned', cwd=upstream)
        revision = (upstream / '.git/refs/heads/main').read_text().strip()
        clones = {}
        for name in ('network', 'local-source', 'patched-on-top'):
            clone = self.root / name
            clone.mkdir()
            git('init', '-q', cwd=clone)
            git('fetch', '-q', '--depth', '1', upstream.as_uri(), revision, cwd=clone)
            git('checkout', '-q', '--force', 'FETCH_HEAD', cwd=clone)
            if name != 'local-source':
                # Recorded as fetched from a network URL; nothing is contacted.
                record = clone / '.git/FETCH_HEAD'
                record.write_text(record.read_text().replace(upstream.as_uri(), 'https://example.invalid/fork'))
            (clone / 'source.c').write_text('patched by the build\n')
            clones[name] = clone
        git('commit', '-q', '-am', 'Local only', cwd=clones['patched-on-top'])
        shutil.rmtree(upstream)
        self.assertEqual(nested_clone_reason(clones['network'] / '.git'), '')
        self.assertIn('not on its remote', nested_clone_reason(clones['local-source'] / '.git'))
        self.assertIn('not on its remote', nested_clone_reason(clones['patched-on-top'] / '.git'))

    def test_snapshot_clone_of_a_local_folder_at_its_detached_pin_is_disposable(self):
        # A source snapshot clones a submodule folder that sits at a detached pin no branch names.
        upstream = self.root / 'checkout-submodule'
        upstream.mkdir()
        git('init', '-q', '-b', 'main', cwd=upstream)
        for name in ('first', 'pinned'):
            (upstream / 'source.c').write_text(name + '\n')
            git('add', 'source.c', cwd=upstream)
            git('commit', '-q', '-m', name, cwd=upstream)
        # Only the folder's detached HEAD reaches the pin: main stays one commit behind.
        git('checkout', '-q', '--detach', cwd=upstream)
        git('branch', '-q', '-f', 'main', 'HEAD~1', cwd=upstream)
        clone = self.root / 'snapshot'
        git('clone', '-q', str(upstream), str(clone), cwd=self.root)
        (clone / 'source.c').write_text('patched by the build\n')
        self.assertEqual(nested_clone_reason(clone / '.git'), '')
        # Work made in the clone exists nowhere else.
        git('commit', '-q', '-am', 'Local only', cwd=clone)
        self.assertIn('not on its remote', nested_clone_reason(clone / '.git'))
        git('reset', '-q', '--hard', 'HEAD~1', cwd=clone)
        # Once the folder no longer reaches the pin, it can be garbage-collected there.
        git('checkout', '-q', 'main', cwd=upstream)
        self.assertIn('not on its remote', nested_clone_reason(clone / '.git'))


class TestEvidenceCleanup(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = SimpleNamespace(root=self.root, results_directory=self.root / 'runs',
                                       descriptor={'test_evidence': ['legacy']})

    def run_folder(self, name, *, status='passed', holds=()):
        run = self.project.results_directory / name
        run.mkdir(parents=True)
        plan = Plan('Fixture', 'Check', {}, (Phase('check', (sys.executable, '-V'), str(run)),),
                    str(self.root / 'workspace'))
        plan.save(run / 'plan.json')
        (run / 'result.json').write_text(json.dumps(dict(schema=1, plan_identity=plan.identity,
            status=status, phases=[dict(id='check', status=status)], holds=list(holds))))
        for name in ('check.log', 'copy.apk', 'summary.json', 'junit.xml', 'receipt.json'):
            (run / name).write_text(name)
        return run

    def test_bulk_evidence_and_entire_run_are_separate_actions(self):
        run = self.run_folder('done')
        legacy = self.root / 'legacy'
        legacy.mkdir()
        loose = legacy / 'old.jsonl'
        loose.write_text('old output')
        os.utime(loose, (time.time() - 90000,) * 2)
        (legacy / 'handoff.json').write_text('keep')
        rows = inventory(self.project)
        self.assertEqual({row['name'] for row in rows}, {'done', 'old.jsonl'})
        self.assertFalse(delete(self.project, rows)['skipped'])
        self.assertFalse(loose.exists())
        self.assertFalse((run / 'copy.apk').exists())
        self.assertFalse((run / 'check.log').exists())
        for name in ('plan.json', 'result.json', 'summary.json', 'junit.xml', 'receipt.json'):
            self.assertTrue((run / name).is_file())
        self.assertFalse(delete(self.project, inventory(self.project), entire=True)['skipped'])
        self.assertEqual(inventory(self.project), [])
        self.assertTrue((legacy / 'handoff.json').is_file())

    def test_unstructured_evidence_folders_are_removed_whole_when_idle(self):
        legacy = self.root / 'legacy'
        old = time.time() - 90000

        def folder(name, *, recent=False):
            path = legacy / name
            (path / 'nested').mkdir(parents=True)
            for file in (path / 'shot.png', path / 'nested' / 'report.json'):
                file.write_text(name)
                os.utime(file, (time.time(),) * 2 if recent else (old, old))
            return path

        stale, fresh, pinned, guarded = (folder('stale'), folder('fresh', recent=True),
                                         folder('pinned'), folder('guarded'))
        (pinned / 'nested' / '.keep').write_text('')
        nested = self.project.results_directory
        self.project.results_directory = guarded
        self.run_folder('unknown', status='unknown')
        self.project.results_directory = nested
        self.project.descriptor = {'test_evidence': ['legacy', 'runs']}
        self.run_folder('done')
        rows = {row['name']: row for row in inventory(self.project)}
        self.assertEqual(rows['stale']['kind'], 'folder')
        self.assertEqual(rows['stale']['bulky_bytes'], rows['stale']['allocated_bytes'])
        self.assertFalse(rows['stale']['protected'])
        self.assertEqual(rows['fresh']['protected'], 'Recently written')
        self.assertEqual(rows['pinned']['protected'], 'Pinned by .keep')
        self.assertIn('External outcome needs review', rows['guarded']['protected'])
        self.assertNotIn('runs', rows)  # A declared results root is never an evidence folder.
        outcome = delete(self.project, [rows[name] for name in ('stale', 'fresh', 'pinned', 'guarded')])
        self.assertEqual(outcome['removed'], [str(stale)])
        self.assertFalse(stale.exists())
        self.assertTrue(all(path.is_dir() for path in (fresh, pinned, guarded)))
        (fresh / 'shot.png').write_text('changed')
        self.assertTrue(delete(self.project, [rows['fresh']])['skipped'])

    def test_copied_build_trees_with_dependency_clones_are_evidence_not_checkouts(self):
        if not shutil.which('git'):
            self.skipTest('Git is required for clone checks')
        legacy = self.root / 'legacy'
        old = time.time() - 90000

        def copy(name, **clone):
            path = legacy / name
            dependency_clone(path / 'tmp/build/deps/gl4es', **clone)
            (path / 'app.ipa').write_text('installer')
            for directory, _, files in os.walk(path):
                for file in files:
                    os.utime(Path(directory) / file, (old, old))
            return path

        pushed, local = copy('pushed'), copy('local', local_commit=True)
        checkout = legacy / 'checkout'
        dependency_clone(checkout)
        rows = {row['name']: row for row in inventory(self.project)}
        self.assertEqual(rows['pushed']['protected'], '')
        self.assertIn('not on its remote', rows['local']['protected'])
        self.assertEqual(rows['checkout']['protected'], 'Contains a source checkout')
        outcome = delete(self.project, [rows[name] for name in ('pushed', 'local', 'checkout')])
        self.assertEqual(outcome['removed'], [str(pushed)])
        self.assertTrue(local.is_dir() and checkout.is_dir())

    def test_stray_folders_in_the_manager_runs_folder_are_loose_evidence(self):
        from build_manager.test_storage import RUNS, STRAY
        runs = self.root / RUNS
        self.project.results_directory = runs
        old = time.time() - 90000

        def folder(name, *files):
            path = runs / name
            (path / 'development').mkdir(parents=True)
            for file in ('development/App-full.ipa', *files):
                (path / file).write_text(name)
                os.utime(path / file, (old, old))
            return path

        stray = folder('devices-icloud-20261217')
        starting = folder('20261217-000000-build-cccccccc', 'plan.json')
        workspace = folder('prepared-' + 'a' * 32)
        self.run_folder('done')
        rows = {row['name']: row for row in inventory(self.project)}
        self.assertEqual(set(rows), {'devices-icloud-20261217', starting.name, 'done'})
        self.assertEqual((rows[stray.name]['kind'], rows[stray.name]['status']), ('folder', STRAY))
        self.assertEqual(rows[stray.name]['protected'], '')
        self.assertEqual(rows[starting.name]['protected'], 'Run is starting or its records are incomplete')
        outcome = delete(self.project, [rows[stray.name], rows[starting.name]])
        self.assertEqual(outcome['removed'], [str(stray)])
        self.assertTrue(starting.is_dir() and workspace.is_dir())
        # Other result folders may be shared with project tools: their loose folders stay unlisted.
        self.project.results_directory = self.root / 'runs'
        folder_elsewhere = self.root / 'runs' / 'tool-output'
        folder_elsewhere.mkdir(parents=True)
        self.assertNotIn('tool-output', {row['name'] for row in inventory(self.project)})

    def test_zipped_app_bundles_in_runs_are_bulky_installers(self):
        run = self.run_folder('done')
        (run / 'artifacts').mkdir()
        (run / 'artifacts/build-simulator-0.zip').write_bytes(b'z' * 8192)
        row, = inventory(self.project)
        self.assertGreaterEqual(row['bulky_bytes'], 8192)
        self.assertFalse(delete(self.project, [row])['skipped'])
        self.assertFalse((run / 'artifacts/build-simulator-0.zip').exists())
        self.assertTrue((run / 'receipt.json').is_file())

    def test_runs_one_topic_down_in_evidence_are_history_and_deletable_runs(self):
        # `run --output tmp/test-results/<topic>/<run>` wrote runs here; History and
        # storage must find them, and never look deeper.
        results = self.project.results_directory
        topic = self.root / 'legacy' / 'brief05'
        self.project.results_directory = topic
        nested = self.run_folder('nested-run')
        direct = self.root / 'legacy' / 'direct-run'
        self.project.results_directory = self.root / 'legacy'
        self.run_folder('direct-run')
        too_deep = topic / 'deeper'
        self.project.results_directory = too_deep
        self.run_folder('ignored-run')
        self.project.results_directory = results
        own = self.run_folder('own-run')
        # Another tool's result.json without the Manager's plan is evidence, not a run.
        foreign = self.root / 'legacy' / 'other-tool'
        foreign.mkdir()
        (foreign / 'result.json').write_text('{"ok": true}')
        (topic / 'other-tool').mkdir()
        (topic / 'other-tool' / 'result.json').write_text('{"ok": true}')
        old = time.time() - 90000
        for path in (topic, too_deep, *topic.rglob('*')):
            os.utime(path, (old, old))

        folders = run_directories(self.project)
        self.assertEqual(folders[0], results)
        self.assertIn(topic, folders)
        self.assertNotIn(too_deep, folders)
        from build_manager.test_storage import run_listing
        primary, extras, plan_required = run_listing(self.project)
        found = {Path(row['path']).parent for row in recent_runs(primary, 100, extra_directories=extras,
                                                                  plan_required=plan_required)}
        self.assertEqual(found, {own, direct, nested})
        self.assertIn(foreign, folders)

        rows = {row['path']: row for row in inventory(self.project)}
        self.assertEqual(rows[str(nested)]['kind'], 'run')
        self.assertEqual(rows[str(nested)]['name'], 'brief05/nested-run')
        self.assertEqual(rows[str(topic)]['kind'], 'folder')
        self.assertNotIn(str(too_deep / 'ignored-run'), rows)
        self.assertEqual(rows[str(foreign)]['kind'], 'folder')
        self.assertNotIn(str(topic / 'other-tool'), rows)
        self.assertFalse(delete(self.project, [rows[str(nested)]], entire=True)['skipped'])
        self.assertFalse((nested / 'result.json').exists())
        self.assertTrue((too_deep / 'ignored-run' / 'result.json').is_file())
        # A run deeper than one topic folder is never accepted for deletion.
        deep_row = dict(rows[str(nested)], path=str(too_deep / 'ignored-run'))
        self.assertTrue(delete(self.project, [deep_row], entire=True)['skipped'])

    def test_folders_outside_declared_evidence_are_not_listed(self):
        self.run_folder('done')
        (self.project.results_directory / 'scratch').mkdir()
        self.assertEqual({row['name'] for row in inventory(self.project)}, {'done'})

    def test_rechecks_locks_holds_and_reviewed_identity(self):
        run = self.run_folder('done')
        self.run_folder('held', holds=[str(self.root / 'workspace')])
        self.run_folder('unknown', status='unknown')
        rows = {row['name']: row for row in inventory(self.project)}
        self.assertTrue(rows['held']['protected'])
        self.assertTrue(rows['unknown']['protected'])
        with workspace_lock(run / 'supervisor.lock'):
            self.assertTrue(delete(self.project, [rows['done']], entire=True)['skipped'])
        report = run / 'result.json'
        report.write_text(report.read_text() + '\n')
        self.assertEqual(len(delete(self.project, list(rows.values()))['skipped']), 3)
        self.assertTrue((run / 'check.log').is_file())

    @unittest.skipUnless(os.name != 'nt', 'Symlink creation requires Windows privileges')
    def test_linked_evidence_is_excluded_and_replacements_are_refused(self):
        run = self.run_folder('done')
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'private.log').write_text('keep')
        (run / 'linked').symlink_to(outside, target_is_directory=True)
        row, = inventory(self.project)
        self.assertFalse(delete(self.project, [row])['skipped'])
        self.assertTrue((outside / 'private.log').is_file())
        run.rename(run.with_name('moved'))
        run.symlink_to(outside, target_is_directory=True)
        self.assertTrue(delete(self.project, [row], entire=True)['skipped'])
        self.assertTrue((outside / 'private.log').is_file())

    def test_dialog_loads_evidence_and_only_enables_allowed_actions(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication, QMessageBox
        from build_manager.storage_ui import StorageDialog

        app = QApplication.instance() or QApplication([])
        run = self.run_folder('done')
        self.run_folder('unknown', status='unknown')
        dialog = StorageDialog(self.project)
        self.addCleanup(dialog.close)

        def finish_worker():
            deadline = time.monotonic() + 5
            while dialog.busy:
                app.processEvents()
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.005)

        finish_worker()
        self.assertEqual(dialog.evidence.topLevelItemCount(), 0)
        dialog.more.click()
        dialog.tabs.setCurrentIndex(dialog.evidence_tab)
        finish_worker()
        items = {dialog.evidence.topLevelItem(index).text(0): dialog.evidence.topLevelItem(index)
                 for index in range(dialog.evidence.topLevelItemCount())}
        items['unknown'].setSelected(True)
        self.assertFalse(dialog.evidence_files.isEnabled())
        self.assertFalse(dialog.evidence_runs.isEnabled())
        items['done'].setSelected(True)
        self.assertTrue(dialog.evidence_files.isEnabled())
        self.assertTrue(dialog.evidence_runs.isEnabled())
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes), \
                patch.object(QMessageBox, 'information'):
            dialog.evidence_files.click()
            finish_worker()
        self.assertFalse((run / 'check.log').exists())
        self.assertTrue((run / 'result.json').is_file())


class CheckoutLayoutTests(unittest.TestCase):
    def test_run_names_sort_by_time_and_name_the_operation(self):
        from datetime import datetime, timezone
        from build_manager.test_storage import run_name
        now = datetime(2026, 12, 11, 9, 5, 7, tzinfo=timezone.utc)
        name = run_name('Build iOS — TestFlight IPA!', now=now)
        self.assertRegex(name, r'^20261211-090507-build-ios-testflight-ipa-[0-9a-f]{8}$')
        self.assertRegex(run_name('', now=now), r'^20261211-090507-[0-9a-f]{8}$')
        self.assertLessEqual(len(run_name('x' * 200, now=now)), 57)

    def test_tmp_layout_keeps_descriptor_and_earlier_tmp_roots_as_history(self):
        from build_manager.test_storage import layout_roots
        root = Path('/checkout')
        roots = layout_roots(root, {'results': 'test-results/build-manager'}, 'tmp')
        self.assertEqual(roots, (root / 'tmp/build-manager/runs', root / 'test-results/build-manager',
                                 root / 'tmp/test-results/build-manager'))
        self.assertEqual(layout_roots(root, {'results': 'tmp/build-manager/runs'}, 'tmp'),
                         (root / 'tmp/build-manager/runs', root / 'tmp/test-results/build-manager'))
        self.assertEqual(layout_roots(root, {'results': 'tmp/build-manager/runs'}, None),
                         (root / 'tmp/build-manager/runs',))

    def test_writer_creates_manager_readme_only_for_the_manager_folder(self):
        from build_manager.test_storage import prepare_writer
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            prepare_writer(root, root / 'tmp/build-manager/runs')
            text = (root / 'tmp/build-manager/README.md').read_text()
            for name in ('tmp/build-manager/runs/', 'tmp/build/', 'tmp/evidence/', 'tmp/scratch/'):
                self.assertIn(name, text)
            prepare_writer(root, root / 'results')
            self.assertFalse((root / 'README.md').exists())
            with self.assertRaisesRegex(ValueError, 'inside the project checkout'):
                prepare_writer(root, root / '../outside')
