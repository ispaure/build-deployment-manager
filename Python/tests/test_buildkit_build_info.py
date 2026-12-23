# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A build names the plan's captured revision, never the live checkout's around a capture."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from build_manager.buildkit import build_info

CLEAN = {key: value for key, value in os.environ.items() if not key.startswith('BUILD_MANAGER_SOURCE_')}


def git(root, *arguments):
    subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', *arguments],
                   cwd=root, check=True, capture_output=True)


class BuildInfoTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        git(self.root, 'init', '-q')
        (self.root / 'a.txt').write_text('a')
        git(self.root, 'add', 'a.txt')
        git(self.root, 'commit', '-q', '-m', 'one')
        self.capture = self.root / 'tmp' / 'build-manager' / 'runs' / 'prepared-x' / 'source'
        self.capture.mkdir(parents=True)

    def test_a_capture_inside_a_checkout_never_takes_the_live_checkouts_revision(self):
        self.assertEqual(build_info.source(self.capture, environment=CLEAN),
                         dict(describe='unknown', commit=None, dirty=None, origin='unknown'))
        found = build_info.source(self.root, environment=CLEAN)
        self.assertEqual(found['origin'], 'checkout')
        self.assertEqual(len(found['commit']), 40)
        (self.root / 'a.txt').write_text('changed')
        self.assertTrue(build_info.revision(self.root, environment=CLEAN).endswith('-dirty'))

    def test_the_plans_captured_revision_wins_wherever_the_build_runs(self):
        environment = dict(CLEAN, BUILD_MANAGER_SOURCE_DESCRIBE='v1.2-3-gabc', BUILD_MANAGER_SOURCE_COMMIT='a' * 40,
                           BUILD_MANAGER_SOURCE_DIRTY='0')
        self.assertEqual(build_info.source(self.capture, environment=environment),
                         dict(describe='v1.2-3-gabc', commit='a' * 40, dirty=False, origin='plan'))
        only_commit = dict(CLEAN, BUILD_MANAGER_SOURCE_COMMIT='b' * 40, BUILD_MANAGER_SOURCE_DIRTY='1')
        self.assertEqual(build_info.revision(self.root, environment=only_commit), 'b' * 12 + '-dirty')

    def test_write_stamps_the_revision_and_facts_and_the_command_matches(self):
        environment = dict(CLEAN, BUILD_MANAGER_SOURCE_DESCRIBE='v2', BUILD_MANAGER_SOURCE_COMMIT='c' * 40)
        path = build_info.write(self.root / 'out', 'device', bundle_id='com.example.app', environment=environment,
                                clock=lambda: datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc), build='42')
        self.assertEqual(path.name, 'build-info-device.json')
        self.assertEqual(json.loads(path.read_text()), dict(
            kind='device', revision='v2', commit='c' * 40, dirty=False, revision_origin='plan',
            built_at='2026-01-02T03:04:05+00:00', bundle_id='com.example.app', build='42'))
        with self.assertRaisesRegex(ValueError, 'lowercase'):
            build_info.write(self.root / 'out', 'Device')
        with self.assertRaisesRegex(ValueError, 'cannot replace revision'):
            build_info.write(self.root / 'out', 'device', environment=environment, revision='forged')
        found = subprocess.run([sys.executable, '-m', 'build_manager.buildkit.build_info', 'write',
                                str(self.root / 'out'), 'simulator', '--fact', 'build=7'], cwd=self.capture,
                               capture_output=True, text=True, env=dict(CLEAN, PYTHONPATH=os.pathsep.join(sys.path)))
        self.assertEqual(found.returncode, 0, found.stderr)
        stamped = json.loads((self.root / 'out' / 'build-info-simulator.json').read_text())
        self.assertEqual((stamped['revision'], stamped['build']), ('unknown', '7'))


if __name__ == '__main__':
    unittest.main()
