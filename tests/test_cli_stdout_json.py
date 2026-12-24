# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Standard output of a CLI command holds only its JSON records, whatever runs during it."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'src'

# Runs the real CLI in a child interpreter so file descriptor 1 is a real pipe. Planning is
# replaced by a step that refreshes a profile through apple_signing._refreshed_resolution, with
# Xcode's build replaced by writers of every kind: a print, a child process that inherits
# stdout, a raw write to descriptor 1 and a C-level write.
SCRIPT = r'''
import ctypes, os, subprocess, sys
from unittest import mock
from build_manager import apple_signing, cli

def noisy_refresh(*args, **kwargs):
    print('print from the refresh')
    subprocess.run([sys.executable, '-c', 'print("child process output")'], check=True)
    os.write(1, b'raw descriptor write\n')
    libc = ctypes.CDLL(None)
    libc.puts(b'C library write')
    libc.fflush(None)
    return ''

def prepare_plan(self, *args, **kwargs):
    declared = dict(bundle_id='io.example.game', icloud=False, container='', entitlements=(), app_groups=())
    values = {'apple.team': 'TEAM000001'}
    resolved = dict(profile='AAAA', team='TEAM000001', entitlements=(), problems=[], icloud_container='')
    with mock.patch.object(apple_signing, 'needs_refresh', return_value='certificate'), \
            mock.patch.object(apple_signing, 'installed_profiles', return_value=[]), \
            mock.patch.object(apple_signing, 'refresh', noisy_refresh), \
            mock.patch.object(apple_signing, 'resolve', return_value=dict(resolved)):
        apple_signing._refreshed.clear()
        apple_signing._refreshed_resolution(declared, values, resolved, [])
    raise ValueError('planning stopped after the refresh for this test')

with mock.patch.object(cli.ManagerAPI, 'prepare_plan', prepare_plan):
    code = cli.main(['--registry', sys.argv[1], 'plan', '--operation', 'Build', '--target', 'ios',
                     '--backend', 'Local', '--output', sys.argv[2]])
print('after the command, stdout is restored')
sys.exit(code)
'''


class JsonOnlyStdoutTests(unittest.TestCase):
    def run_cli(self, *extra):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            return subprocess.run([sys.executable, '-c', SCRIPT, str(Path(temp) / 'registry'), str(Path(temp) / 'plan.json')],
                                  capture_output=True, text=True, timeout=120,
                                  env=dict(os.environ, PYTHONPATH=str(SRC), QT_QPA_PLATFORM='offscreen'))

    def test_a_plan_whose_profile_refresh_writes_to_stdout_still_prints_only_json(self):
        result = self.run_cli()
        lines = result.stdout.splitlines()
        # The command's one record, then the line printed after main() returned.
        self.assertEqual(len(lines), 2, result.stdout + result.stderr)
        record = json.loads(lines[0])
        self.assertEqual((record['command'], record['ok']), ('plan', False))
        self.assertIn('planning stopped after the refresh', record['error']['message'])
        self.assertEqual(lines[1], 'after the command, stdout is restored')
        for stray in ('print from the refresh', 'child process output', 'raw descriptor write', 'C library write'):
            self.assertIn(stray, result.stderr)
            self.assertNotIn(stray, result.stdout)

    def test_slot_and_simulator_keep_stdout_for_the_command_they_run(self):
        from build_manager import cli
        self.assertEqual(cli.STDOUT_COMMANDS, {'slot', 'simulator'})

    def test_a_captured_stdout_is_left_alone(self):
        import io
        from contextlib import redirect_stdout
        from build_manager import cli
        captured = io.StringIO()
        with redirect_stdout(captured), cli.json_only_stdout():
            print('inside')
            cli.emit(dict(command='list', ok=True))
        self.assertEqual(captured.getvalue().splitlines(), ['inside', json.dumps(dict(command='list', ok=True))])
        self.assertIsNone(cli.RECORDS)


if __name__ == '__main__':
    unittest.main()
