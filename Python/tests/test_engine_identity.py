# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A waiting run continues past Manager edits to docs or tests, but still reviews edits to code it runs."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from build_manager import Phase, Plan
from build_manager.identity import checkout_identity, engine_change, engine_review, used_by_runs


def git(root, *args):
    subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)


class EngineIdentityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def checkout(self):
        repository = self.root / 'manager'
        (repository / 'Python/build_manager').mkdir(parents=True)
        (repository / 'docs').mkdir()
        (repository / 'Python/build_manager/executor.py').write_text('RUN = 1\n')
        (repository / 'docs/cli.md').write_text('# CLI\n')
        git(repository, 'init', '-q')
        git(repository, 'add', '.')
        git(repository, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'Start')
        return repository

    def engine(self, repository):
        return dict(api=1, manager=checkout_identity(repository), commonUtils=dict(commit='c' * 40, dirty=False,
                                                                                    fingerprint='f' * 64))

    def test_edits_only_to_docs_tests_or_scratch_let_a_run_continue(self):
        repository = self.checkout()
        started = self.engine(repository)
        (repository / 'docs/cli.md').write_text('# CLI\n\nMore.\n')
        (repository / 'Python/tests').mkdir()
        (repository / 'Python/tests/test_new.py').write_text('pass\n')
        now = self.engine(repository)
        self.assertNotEqual(started, now)
        self.assertEqual(engine_change(started, now),
                         dict(review=False, unused=['manager: Python/tests/test_new.py', 'manager: docs/cli.md']))
        self.assertIsNone(engine_review(started, now))
        # Further edits to the same files, from an already-dirty start, still continue.
        (repository / 'docs/cli.md').write_text('# CLI\n\nEven more.\n')
        self.assertFalse(engine_change(now, self.engine(repository))['review'])

    def test_edits_to_code_a_run_executes_or_a_new_commit_need_review(self):
        repository = self.checkout()
        started = self.engine(repository)
        (repository / 'Python/build_manager/executor.py').write_text('RUN = 2\n')
        edited = self.engine(repository)
        self.assertTrue(engine_change(started, edited)['review'])
        self.assertEqual(engine_review(started, edited)['previous'], started)
        (repository / 'Python/build_manager/executor.py').write_text('RUN = 1\n')
        (repository / 'docs/cli.md').write_text('# Changed\n')
        git(repository, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qam', 'Docs')
        self.assertTrue(engine_change(started, self.engine(repository))['review'])
        # An identity recorded before per-file changes existed, or a dirty one without them, compares strictly.
        legacy = deepcopy(started)
        legacy['manager'].update(dirty=True)
        self.assertTrue(engine_change(legacy, started)['review'])
        for path in ('Python/build_manager/x.py', 'pyproject.toml', 'requirements.txt', 'Python/commonUtils'):
            self.assertTrue(used_by_runs(path), path)
        for path in ('docs/user/cli.md', 'Python/tests/test_x.py', 'tmp/scratch/log', 'README.md'):
            self.assertFalse(used_by_runs(path), path)

    def test_a_resume_records_unused_edits_instead_of_asking_for_review(self):
        from build_manager.api import run_plan
        repaired = self.root / 'repaired'
        phase = Phase('build', (sys.executable, '-c', f'import pathlib,sys; sys.exit(0 if pathlib.Path({str(repaired)!r}).exists() else 1)'),
                      str(self.root), effect='build')
        plan = Plan('Fixture', 'Build', {}, (phase,), str(self.root / 'workspace'))
        output = self.root / 'run'
        first = run_plan(plan, output, expected_identity=plan.identity)
        self.assertEqual(first['status'], 'failed')
        if 'changes' not in first['engine']['manager'] and first['engine']['manager'].get('dirty'):
            self.skipTest('This checkout has too many edits to record per file.')
        edited = deepcopy(first['engine'])
        edited['manager'] = dict(edited['manager'], dirty=True, fingerprint='e' * 64,
                                 changes={**first['engine']['manager'].get('changes', {}), 'docs/new.md': 'a' * 64})
        repaired.touch()
        with patch('build_manager.identity.capture_engine_source_identity', return_value=edited):
            second = run_plan(plan, output, expected_identity=plan.identity, resume=True)
        self.assertEqual(second['status'], 'passed')
        self.assertEqual(second['engine'], edited)
        self.assertEqual(second['engine_history'][-1]['unused_changes'], ['manager: docs/new.md'])
        self.assertIsNone(second['engine_history'][-1]['identity'])


if __name__ == '__main__':
    unittest.main()
