# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Ticked submodules move to their branch tip before a plan captures, in real Git checkouts, or say why not."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import Executor
from build_manager import submodule_sync
from build_manager.api import ManagerAPI
from build_manager.bridge import ProjectBridge, moved_submodules
from build_manager.cli import main
from build_manager.onboarding import probe_adapter, scaffold
from build_manager.registry import Registry
from build_manager.review_presentation import prepare_review_data

PATH = 'vendor/library'


def git(folder, *args):
    return subprocess.run(['git', '-C', str(folder), '-c', 'protocol.file.allow=always', *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class Checkout:
    """A bare library remote, a project checkout that pins it at vendor/library, and the project's own remote."""

    def __init__(self, temp):
        self.temp = temp
        self.remote = temp / 'library.git'
        git(temp, 'init', '-q', '--bare', '-b', 'main', str(self.remote))
        self.upstream = temp / 'library-work'
        git(temp, 'clone', '-q', str(self.remote), str(self.upstream))
        git(self.upstream, 'checkout', '-q', '-b', 'main')
        self.first = self.publish('one')
        self.root = temp / 'project'
        self.root.mkdir()
        git(self.root, 'init', '-q', '-b', 'main')
        (self.root / 'readme.txt').write_text('project')
        git(self.root, 'add', 'readme.txt')
        git(self.root, 'submodule', 'add', '-q', str(self.remote), PATH)
        git(self.root, 'commit', '-qm', 'pin the library')
        self.project_remote = temp / 'project.git'
        git(temp, 'init', '-q', '--bare', str(self.project_remote))
        git(self.root, 'remote', 'add', 'origin', str(self.project_remote))
        git(self.root, 'push', '-q', 'origin', 'main')
        self.profile = temp / 'registry/projects/project/profile.json'

    def publish(self, text, branch='main'):
        """Commit text to the library and push it; return the new commit."""
        (self.upstream / 'a.txt').write_text(text)
        git(self.upstream, 'add', 'a.txt')
        git(self.upstream, 'commit', '-qm', text)
        git(self.upstream, 'push', '-q', 'origin', 'HEAD:' + branch)
        return git(self.upstream, 'rev-parse', 'HEAD')

    def head(self, folder=None):
        return git(folder or self.root, 'rev-parse', 'HEAD')

    def submodule_head(self):
        return self.head(self.root / PATH)

    def tick(self, **values):
        submodule_sync.configure(self.root, self.profile, update=[PATH], **values)

    def sync(self, **options):
        return submodule_sync.sync(self.root, self.profile, **options)


def isolated_git(temp):
    """Keep the user's Git configuration (signing, hooks, identity) out of the fixtures."""
    (temp / 'gitconfig').write_text('')
    return mock.patch.dict(os.environ, {
        'GIT_CONFIG_GLOBAL': str(temp / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
        'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid'})


class SubmoduleSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(isolated_git(self.temp))
        self.checkout = Checkout(self.temp)

    def only(self, outcome):
        self.assertEqual(len(outcome['submodules']), 1, outcome)
        return outcome['submodules'][0]

    def test_a_ticked_submodule_behind_its_branch_moves_and_only_its_pin_is_committed(self):
        checkout = self.checkout
        before, pushed = checkout.head(), git(checkout.project_remote, 'rev-parse', 'main')
        second = checkout.publish('two')
        checkout.tick()
        outcome = checkout.sync()
        row = self.only(outcome)
        self.assertEqual((row['status'], row['from'], row['to'], row['branch'], row['remote']),
                         ('moved', checkout.first, second, 'main', 'origin'))
        self.assertEqual(checkout.submodule_head(), second)
        self.assertEqual(git(checkout.root, 'rev-parse', 'HEAD~1'), before)
        self.assertEqual(outcome['commit'], checkout.head())
        self.assertEqual(git(checkout.root, 'log', '-1', '--format=%B'), 'Update library to the latest shared version')
        self.assertEqual(git(checkout.root, 'show', '--name-only', '--format=', 'HEAD'), PATH)
        self.assertEqual(git(checkout.root, 'status', '--porcelain'), '')
        # Nothing is pushed.
        self.assertEqual(git(checkout.project_remote, 'rev-parse', 'main'), pushed)
        # A capture that reads the new commit's gitlinks builds what is checked out.
        pin = submodule_sync.committed_pin(checkout.root, PATH)
        self.assertEqual(pin, second)
        self.assertEqual(moved_submodules(checkout.root, dict(selection='working-tree', gitlinks={PATH: pin})), {})
        lines = submodule_sync.summary_lines(outcome)
        self.assertEqual(lines[0], f'Submodule update: {PATH}: updated {checkout.first[:7]} → {second[:7]} (origin/main)')
        self.assertIn('not pushed', lines[1])

    def test_a_current_submodule_is_reported_and_nothing_is_committed(self):
        checkout = self.checkout
        before = checkout.head()
        checkout.tick()
        outcome = checkout.sync()
        row = self.only(outcome)
        self.assertEqual((row['status'], row['to'], row['checked_out']), ('current', checkout.first, False))
        self.assertEqual((outcome['commit'], checkout.head()), ('', before))
        self.assertIn('already at the latest origin/main', submodule_sync.summary_lines(outcome)[0])

    def test_a_submodule_checked_out_behind_its_current_pin_is_checked_out_to_match_without_a_commit(self):
        checkout = self.checkout
        second = checkout.publish('two')
        git(checkout.root / PATH, 'pull', '-q', 'origin', 'main')
        git(checkout.root, 'commit', '-qam', 'pin two')
        git(checkout.root / PATH, 'checkout', '-q', '--detach', checkout.first)
        before = checkout.head()
        checkout.tick()
        row = self.only(checkout.sync())
        self.assertEqual((row['status'], row['checked_out']), ('current', True))
        self.assertEqual((checkout.submodule_head(), checkout.head()), (second, before))

    def test_edits_or_untracked_files_in_the_submodule_leave_it_alone(self):
        checkout = self.checkout
        checkout.publish('two')
        checkout.tick()
        before = checkout.head()
        for name, reason in (('a.txt', 'it has uncommitted edits'), ('new.txt', 'it has untracked files')):
            with self.subTest(reason=reason):
                (checkout.root / PATH / name).write_text('local')
                row = self.only(checkout.sync())
                self.assertEqual((row['status'], row['reason']), ('skipped', reason))
                self.assertEqual((checkout.submodule_head(), checkout.head()), (checkout.first, before))
                git(checkout.root / PATH, 'checkout', '-q', '--', '.')
                git(checkout.root / PATH, 'clean', '-qfd')

    def test_an_unpushed_submodule_commit_leaves_it_alone(self):
        checkout = self.checkout
        checkout.publish('two')
        folder = checkout.root / PATH
        (folder / 'b.txt').write_text('mine')
        git(folder, 'add', 'b.txt')
        git(folder, 'commit', '-qm', 'local work')
        local = checkout.submodule_head()
        before = checkout.head()
        checkout.tick()
        row = self.only(checkout.sync())
        self.assertEqual(row['status'], 'skipped')
        self.assertIn('unpushed work', row['reason'])
        self.assertEqual((checkout.submodule_head(), checkout.head()), (local, before))

    def test_unrelated_staged_and_modified_files_stay_out_of_the_commit(self):
        checkout = self.checkout
        checkout.publish('two')
        (checkout.root / 'staged.txt').write_text('staged')
        git(checkout.root, 'add', 'staged.txt')
        (checkout.root / 'readme.txt').write_text('edited, not staged')
        checkout.tick()
        outcome = checkout.sync()
        self.assertEqual(self.only(outcome)['status'], 'moved')
        self.assertEqual(git(checkout.root, 'show', '--name-only', '--format=', 'HEAD'), PATH)
        self.assertEqual(git(checkout.root, 'diff', '--cached', '--name-only'), 'staged.txt')
        self.assertEqual(git(checkout.root, 'diff', '--name-only'), 'readme.txt')

    def test_a_staged_pin_change_that_is_not_on_the_branch_is_left_alone(self):
        checkout = self.checkout
        checkout.publish('two')
        folder = checkout.root / PATH
        git(folder, 'checkout', '-q', '-b', 'experiment')
        (folder / 'c.txt').write_text('experiment')
        git(folder, 'add', 'c.txt')
        git(folder, 'commit', '-qm', 'experiment')
        experiment = checkout.submodule_head()
        git(checkout.root, 'add', PATH)
        git(folder, 'checkout', '-q', '--detach', checkout.first)
        before = checkout.head()
        checkout.tick()
        row = self.only(checkout.sync())
        self.assertEqual(row['status'], 'skipped')
        self.assertIn('staged pin change to ' + experiment[:7], row['reason'])
        self.assertEqual(checkout.head(), before)
        self.assertEqual(git(checkout.root, 'diff', '--cached', '--name-only'), PATH)

    def test_a_failed_fetch_leaves_the_submodule_and_says_so(self):
        checkout = self.checkout
        checkout.publish('two')
        git(checkout.root / PATH, 'remote', 'set-url', 'origin', str(self.temp / 'missing.git'))
        checkout.tick()
        before = checkout.head()
        row = self.only(checkout.sync())
        self.assertEqual(row['status'], 'skipped')
        self.assertTrue(row['reason'].startswith('fetching origin/main failed: '), row['reason'])
        self.assertEqual((checkout.submodule_head(), checkout.head()), (checkout.first, before))

    def test_nothing_happens_while_the_setting_is_off(self):
        checkout = self.checkout
        checkout.publish('two')
        before = checkout.head()
        self.assertIsNone(checkout.sync())
        with submodule_sync.preparing(checkout.root, checkout.profile) as outcome:
            self.assertIsNone(outcome)
        self.assertEqual((checkout.submodule_head(), checkout.head()), (checkout.first, before))
        checkout.tick()
        submodule_sync.configure(checkout.root, checkout.profile, no_update=[PATH])
        self.assertIsNone(checkout.sync())
        self.assertEqual(json.loads(checkout.profile.read_text())['values'], {})

    def test_a_plan_of_a_fixed_revision_never_moves_anything(self):
        checkout = self.checkout
        checkout.publish('two')
        checkout.tick()
        before = checkout.head()
        with submodule_sync.preparing(checkout.root, checkout.profile, revision=before) as outcome:
            row = self.only(outcome)
        self.assertEqual((row['status'], row['reason']), ('skipped', 'the plan builds the fixed revision ' + before))
        self.assertEqual((checkout.submodule_head(), checkout.head()), (checkout.first, before))
        # HEAD follows the checkout, so it is updated.
        self.assertEqual(self.only(checkout.sync(revision='HEAD'))['status'], 'moved')

    def test_the_followed_branch_comes_from_the_setting_then_gitmodules_then_the_remote_default(self):
        checkout = self.checkout
        release = checkout.publish('release', branch='release')
        checkout.tick(branches={PATH: 'release'})
        row = self.only(checkout.sync())
        self.assertEqual((row['status'], row['branch'], row['to']), ('moved', 'release', release))
        listed, = submodule_sync.choices(checkout.root, checkout.profile)
        self.assertEqual((listed['branch'], listed['follows'], listed['default_branch'], listed['default_origin']),
                         ('release', 'release', 'main', "origin's default branch"))
        submodule_sync.configure(checkout.root, checkout.profile, reset_branches=[PATH])
        git(checkout.root, 'config', '--file', '.gitmodules', f'submodule.{PATH}.branch', 'stable')
        listed, = submodule_sync.choices(checkout.root, checkout.profile)
        self.assertEqual((listed['follows'], listed['default_origin']), ('stable', '.gitmodules'))
        row = self.only(checkout.sync())
        self.assertEqual((row['status'], row['reason']), ('skipped', 'fetching origin/stable failed: '
                                                          "couldn't find remote ref refs/heads/stable"))

    def test_a_refused_commit_puts_the_submodule_back(self):
        checkout = self.checkout
        checkout.publish('two')
        hook = checkout.root / '.git/hooks/pre-commit'
        hook.write_text('#!/bin/sh\necho refused by hook >&2\nexit 1\n')
        hook.chmod(0o755)
        before = checkout.head()
        checkout.tick()
        outcome = checkout.sync()
        row = self.only(outcome)
        self.assertEqual(row['status'], 'skipped')
        self.assertIn('committing the pin here failed: refused by hook', row['reason'])
        self.assertIn('left at ' + checkout.first[:7], row['reason'])
        self.assertEqual((checkout.submodule_head(), checkout.head(), outcome['commit']), (checkout.first, before, ''))
        self.assertEqual(git(checkout.root, 'status', '--porcelain'), '')

    def test_a_checkout_mid_merge_is_left_alone(self):
        checkout = self.checkout
        checkout.publish('two')
        (checkout.root / '.git/MERGE_HEAD').write_text(checkout.head() + '\n')
        checkout.tick()
        row = self.only(checkout.sync())
        self.assertEqual((row['status'], row['reason']), ('skipped', 'the checkout is in the middle of a merge'))

    def test_plans_of_one_checkout_take_turns(self):
        from commonUtils.persistence.locking import file_lock
        checkout = self.checkout
        checkout.tick()
        path = submodule_sync.lock_path(checkout.root)
        self.assertEqual(path.parent, checkout.root / '.git')
        with file_lock(path) as held:
            self.assertTrue(held)
            with self.assertRaisesRegex(ValueError, 'still updating its submodules'):
                with submodule_sync.checkout_lock(path, wait=.6):
                    pass
            with self.assertRaisesRegex(ValueError, 'cancelled'):
                with submodule_sync.checkout_lock(path, cancelled=lambda: True):
                    pass
        with submodule_sync.preparing(checkout.root, checkout.profile) as outcome:
            self.assertEqual(self.only(outcome)['status'], 'current')
            with file_lock(path) as again:
                self.assertFalse(again)  # held until the capture ends

    def test_settings_rows_save_and_validate(self):
        checkout = self.checkout
        rows = submodule_sync.rows(checkout.root, checkout.profile)
        update, branch = submodule_sync.update_key(PATH), submodule_sync.branch_key(PATH)
        self.assertEqual(list(rows), [update, branch])
        self.assertEqual((rows[update]['kind'], rows[update]['value'], rows[update]['section']), ('bool', False, 'Submodules'))
        self.assertEqual(rows[update]['reset'], dict(value=False, origin='Manager default', overridden=False))
        self.assertEqual(rows[branch]['description'], "Blank follows main (origin's default branch).")
        submodule_sync.save(checkout.root, checkout.profile, {update: True, branch: ' release '})
        self.assertEqual(json.loads(checkout.profile.read_text())['values'], {update: True, branch: 'release'})
        rows = submodule_sync.rows(checkout.root, checkout.profile)
        self.assertEqual((rows[update]['value'], rows[update]['origin'], rows[branch]['value']),
                         (True, 'private project settings', 'release'))
        submodule_sync.save(checkout.root, checkout.profile, {update: False}, [branch])
        self.assertEqual(json.loads(checkout.profile.read_text())['values'], {})
        for changes in ({update: 'yes'}, {branch: 'bad..name'}, {branch: '-x'}, {'submodules.other.update': True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                submodule_sync.save(checkout.root, checkout.profile, changes)
        with self.assertRaisesRegex(ValueError, 'Not a submodule in .gitmodules: vendor/other'):
            submodule_sync.configure(checkout.root, checkout.profile, update=['vendor/other'])
        with self.assertRaisesRegex(ValueError, 'one change per submodule'):
            submodule_sync.configure(checkout.root, checkout.profile, update=[PATH], no_update=[PATH])
        self.assertEqual(submodule_sync.rows(self.temp, None), {})


class PlanIntegrationTests(unittest.TestCase):
    """A command project whose source includes the submodule builds the update the review names."""

    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(isolated_git(self.temp))
        self.checkout = Checkout(self.temp)
        root = self.checkout.root
        scaffold(root, 'Example', 'org.example.submodules', [sys.executable, '-c', 'pass'])
        path = root / 'build-project.json'
        data = json.loads(path.read_text())
        data['commands']['source'] = ['readme.txt', PATH + '/a.txt']
        row = data['commands']['operations']['Check'][0]
        row['argv'] = [sys.executable, '-c', "from pathlib import Path; "
                       f"Path(r'{{output}}/library.txt').write_text(Path('{PATH}/a.txt').read_text())"]
        row['artifacts'] = ['library.txt']
        path.write_text(json.dumps(data))
        (root / '.gitignore').write_text('tmp/\n')
        git(root, 'add', 'build-project.json', '.gitignore')
        git(root, 'commit', '-qm', 'describe the project')
        self.registry = Registry(self.temp / 'registry')
        self.key = self.registry.add(root)
        self.second = self.checkout.publish('two')

    def cli(self, *argv):
        stream = StringIO()
        with redirect_stdout(stream), mock.patch('sys.stderr', StringIO()) as errors:
            code = main(['--registry', str(self.temp / 'registry'), *argv])
        record = json.loads(stream.getvalue().splitlines()[-1])
        self.assertEqual(code, 0, record)
        return record, errors.getvalue()

    def test_the_cli_sets_and_reads_the_setting_and_a_plan_builds_the_update(self):
        shown, _ = self.cli('settings', 'submodules', '--project', 'Example')
        self.assertEqual([(row['path'], row['update'], row['follows']) for row in shown['submodules']],
                         [(PATH, False, 'main')])
        set_, _ = self.cli('settings', 'submodules', '--project', 'Example', '--update', PATH)
        self.assertTrue(set_['submodules'][0]['update'])
        bridge = ProjectBridge(self.registry, self.key)
        self.assertEqual(json.loads(bridge.settings_profile_path().read_text())['values'],
                         {submodule_sync.update_key(PATH): True})
        settings = bridge.load_settings()
        self.assertTrue(settings[submodule_sync.update_key(PATH)]['value'])
        # A check-project preparation runs nothing, so it moves nothing.
        before = self.checkout.head()
        probe_adapter(self.registry, self.key, prepare_plan_matrix=True)
        self.assertEqual((self.checkout.head(), self.checkout.submodule_head()), (before, self.checkout.first))

        record, errors = self.cli('plan', '--project', 'Example', '--operation', 'Check', '--target', 'host',
                                  '--backend', 'Local', '--output', str(self.temp / 'plan.json'))
        row, = record['submodule_sync']['submodules']
        self.assertEqual((row['status'], row['from'], row['to']), ('moved', self.checkout.first, self.second))
        self.assertIn(f'{PATH}: updated', errors)
        from build_manager.models import Plan
        plan = Plan.load(self.temp / 'plan.json')
        self.assertEqual(record['identity'], plan.identity)
        self.assertEqual(plan.adapter['submodule_sync'], record['submodule_sync'])
        self.assertNotIn('moved_submodules', plan.adapter)
        self.assertEqual(plan.source['commit'], self.checkout.head())
        self.assertNotEqual(plan.source['commit'], before)
        review = prepare_review_data(plan, fields=(), capability=None, proposal=None)
        self.assertIn(f'Submodule update: {PATH}: updated {self.checkout.first[:7]} → {self.second[:7]}',
                      review.captured_summary)
        result = Executor().run(plan, self.temp / 'run')
        self.assertEqual(result['status'], 'passed', result)
        self.assertEqual(Path(plan.phases[0].artifacts[0]).read_text(), 'two')
        # Running or resuming the reviewed plan never updates again.
        third = self.checkout.publish('three')
        self.assertEqual(Executor().run(Plan.load(self.temp / 'plan.json'), self.temp / 'rerun')['status'], 'passed')
        self.assertEqual(self.checkout.submodule_head(), self.second)
        # The next plan does.
        again = ManagerAPI(self.temp / 'registry').prepare_plan('Check', 'host', 'Local', project='Example')
        self.assertEqual(again.adapter['submodule_sync']['submodules'][0]['to'], third)

    def test_a_plan_without_ticked_submodules_records_nothing(self):
        plan = ProjectBridge(self.registry, self.key).make_plan('Check', 'host', 'Local')
        self.assertNotIn('submodule_sync', plan.adapter)
        self.assertEqual(self.checkout.submodule_head(), self.checkout.first)

    def test_a_journey_updates_before_its_adapter_captures_and_holds_the_lock_meanwhile(self):
        from commonUtils.persistence.locking import file_lock
        ManagerAPI(self.temp / 'registry').submodule_settings('Example', update=[PATH])
        bridge = ProjectBridge(self.registry, self.key)
        seen = []

        def adapter(action, **values):
            with file_lock(submodule_sync.lock_path(self.checkout.root)) as free:
                seen.append((action, values.get('revision'), self.checkout.submodule_head(), free))
            raise ValueError('stop after the capture')
        with mock.patch('build_manager.journeys.build_journey_intent', return_value={}), \
                mock.patch.object(bridge, 'call', side_effect=adapter), \
                self.assertRaisesRegex(ValueError, 'stop after the capture'):
            bridge.make_journey('validate', [], [], revision='working-tree')
        self.assertEqual(seen, [('journey_plan', 'working-tree', self.second, False)])
        with file_lock(submodule_sync.lock_path(self.checkout.root)) as free:
            self.assertTrue(free)  # released when preparation ends, even by failing

    def test_project_settings_save_the_section_without_the_adapter(self):
        bridge = ProjectBridge(self.registry, self.key)
        name = submodule_sync.branch_key(PATH)
        self.assertEqual(bridge.save_settings({name: 'release'}), {})
        self.assertEqual(bridge.load_settings()[name]['value'], 'release')
        bridge.save_settings({}, resets=[name])
        self.assertEqual(bridge.load_settings()[name]['value'], '')


if __name__ == '__main__':
    unittest.main()
