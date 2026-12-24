# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A failed plan or run keeps its reason in the Manager's bounded failure log."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from build_manager import cli_failures

SRC = Path(__file__).resolve().parents[1] / 'src'


class KeepTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def test_failed_planning_and_runs_are_kept_and_others_are_not(self):
        args = SimpleNamespace(project='Game', output=None)
        failed = dict(command='plan', ok=False, error=dict(code='request_failed', message='Profile changed mid-plan.'))
        path = cli_failures.keep(failed, args, self.directory)
        self.assertEqual(path, self.directory / 'logs' / 'cli-failures.jsonl')
        self.assertEqual(oct(path.stat().st_mode & 0o777), '0o600')
        run = dict(command='run', ok=False, status='failed', output='/runs/1',
                   phases=[dict(id='build-device', status='failed', exit_code=65), dict(id='install', status='skipped')])
        cli_failures.keep(run, SimpleNamespace(project=None, output=None), self.directory)
        for record in (dict(command='plan', ok=True), dict(command='queue', ok=False, error=dict(message='x'))):
            self.assertIsNone(cli_failures.keep(record, args, self.directory))
        rows = cli_failures.read(self.directory)
        self.assertEqual([(row['command'], row['project'], row['code'], row['message']) for row in rows],
                         [('run', '', 'failed', 'Step build-device failed (exit 65)'),
                          ('plan', 'Game', 'request_failed', 'Profile changed mid-plan.')])
        self.assertEqual(rows[0]['output'], '/runs/1')
        self.assertTrue(rows[0]['at'].endswith('+00:00'))

    def test_a_resume_names_its_runs_project_and_a_paused_run_is_not_kept(self):
        run = self.directory / 'runs' / 'paused'
        run.mkdir(parents=True)
        (run / 'plan.json').write_text(json.dumps(dict(adapter=dict(project_id='org.example.game'))))
        self.assertIsNone(cli_failures.keep(dict(command='run', ok=False, status='awaiting_review', output=str(run)),
                                            SimpleNamespace(project='Game', output=None), self.directory))
        previous = Path.cwd()
        os.chdir(self.directory)
        try:  # resume takes the run folder relative to where it was started, and names no project
            cli_failures.keep(dict(command='resume', ok=False, error=dict(code='request_failed', message='Changed.')),
                              SimpleNamespace(project=None, output='runs/paused'), self.directory)
        finally:
            os.chdir(previous)
        rows = cli_failures.read(self.directory)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['project'], 'org.example.game')
        self.assertEqual(rows[0]['output'], str(run.resolve()))

    def test_secrets_are_redacted_and_messages_bounded(self):
        with mock.patch.dict(os.environ, {'FIXTURE_TOKEN': 'very-secret-value-123'}):
            cli_failures.keep(dict(command='start', ok=False, error=dict(message='auth very-secret-value-123 ' + 'x' * 5000)),
                              None, self.directory)
        row = cli_failures.read(self.directory)[0]
        self.assertNotIn('very-secret-value-123', row['message'])
        self.assertLessEqual(len(row['message']), cli_failures.MAX_MESSAGE)

    def test_the_log_rotates_so_two_files_bound_it(self):
        with mock.patch.object(cli_failures, 'MAX_BYTES', 600):
            for index in range(20):
                cli_failures.keep(dict(command='plan', ok=False, error=dict(message=f'failure {index:02d}')), None,
                                  self.directory)
        logs = self.directory / 'logs'
        self.assertEqual(sorted(path.name for path in logs.glob('*.jsonl')), ['cli-failures.1.jsonl', 'cli-failures.jsonl'])
        self.assertTrue(all(path.stat().st_size <= 600 for path in logs.glob('*.jsonl')))
        self.assertEqual(cli_failures.read(self.directory, limit=1)[0]['message'], 'failure 19')

    def test_a_log_that_cannot_be_written_never_fails_the_command(self):
        (self.directory / 'logs').write_text('a file where the folder goes')
        self.assertIsNone(cli_failures.keep(dict(command='plan', ok=False, error=dict(message='x')), None, self.directory))


class CommandTests(unittest.TestCase):
    def test_a_failing_plan_from_the_cli_is_kept_with_its_project_and_message(self):
        with TemporaryDirectory() as temp:
            registry = Path(temp) / 'registry'
            result = subprocess.run(
                [sys.executable, '-m', 'build_manager.cli', '--registry', str(registry), 'plan', '--project', 'Missing',
                 '--operation', 'Build', '--target', 'ios', '--backend', 'Local', '--output', str(Path(temp) / 'p.json')],
                capture_output=True, text=True, timeout=120, env=dict(os.environ, PYTHONPATH=str(SRC)))
            record = json.loads(result.stdout.splitlines()[-1])
            self.assertFalse(record['ok'])
            rows = cli_failures.read(registry)
            self.assertEqual(len(rows), 1, result.stderr)
            self.assertEqual((rows[0]['command'], rows[0]['project']), ('plan', 'Missing'))
            self.assertEqual(rows[0]['message'], record['error']['message'])


if __name__ == '__main__':
    unittest.main()
