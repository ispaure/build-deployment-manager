# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Host tools a project declares install themselves at their pin, verified, before a step runs."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from urllib.error import URLError

from build_manager import Executor, Phase, Plan, host_tools
from build_manager.firebase_tools import DIRECTORY_ENVIRONMENT


class FakeTool(host_tools.ManagedTool):
    name, version = 'rust', '9.9.9'

    def __init__(self, folder, failure=None):
        self.folder, self.failure, self.installs = folder, failure, 0

    def ready(self):
        return (self.folder / 'rust-9.9.9/.complete').is_file()

    def path(self):
        return self.folder / 'rust-9.9.9/bin'

    def install(self):
        self.installs += 1
        if self.failure:
            raise self.failure
        (self.folder / 'rust-9.9.9/bin').mkdir(parents=True)
        (self.folder / 'rust-9.9.9/.complete').write_text('done')


class DeclaredHostToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, {DIRECTORY_ENVIRONMENT: str(self.temp / 'tools')}))

    def use(self, tool):
        return mock.patch.object(host_tools, 'MANAGED', (tool,))

    def test_a_missing_pin_installs_once_and_a_ready_one_stays_quiet(self):
        tool, notes = FakeTool(self.temp / 'tools'), []
        with self.use(tool):
            self.assertEqual(host_tools.ensure(['rust'], notes.append), ['rust'])
            self.assertEqual(host_tools.ensure(['rust'], notes.append), [])
        self.assertEqual(tool.installs, 1)
        self.assertEqual(len(notes), 1)
        self.assertIn('pinned rust 9.9.9', notes[0])
        # A pin bump names a new folder, so the next run installs it.
        bumped = FakeTool(self.temp / 'tools')
        bumped.version = '9.9.10'
        bumped.ready = lambda: (self.temp / 'tools/rust-9.9.10/.complete').is_file()
        bumped.install = lambda: (self.temp / 'tools/rust-9.9.10').mkdir() or (
            self.temp / 'tools/rust-9.9.10/.complete').write_text('done')
        with self.use(bumped):
            self.assertEqual(host_tools.ensure(['rust']), ['rust'])

    def test_offline_and_checksum_failures_refuse_with_the_reason(self):
        offline = FakeTool(self.temp / 'tools', URLError('nodename nor servname provided'))
        with self.use(offline), self.assertRaisesRegex(RuntimeError, 'Cannot download the pinned rust 9.9.9: '
                                                                     'nodename.*only verified pinned copies'):
            host_tools.ensure(['rust'])
        tampered = FakeTool(self.temp / 'tools', RuntimeError('rustup-init download failed its pinned checksum.'))
        with self.use(tampered), self.assertRaisesRegex(RuntimeError, 'checksum. The download was discarded'):
            host_tools.ensure(['rust'])
        self.assertFalse(tampered.ready())
        with self.assertRaisesRegex(ValueError, 'distinct Manager-installed tools'):
            host_tools.validate_declared(['rust', 'gcc'])
        with self.assertRaisesRegex(ValueError, 'distinct'):
            host_tools.validate_declared(['rust', 'rust'])

    def plan(self, tools):
        phase = Phase('build', (sys.executable, '-c', 'print("built")'), str(self.temp), effect='test')
        return Plan('Fixture', 'Build', {}, (phase,), str(self.temp / 'workspace'),
                    adapter=dict(host_tools=tools) if tools else {})

    def test_a_run_installs_declared_tools_before_its_steps_and_fails_a_step_it_cannot_install(self):
        tool = FakeTool(self.temp / 'tools')
        with self.use(tool):
            report = Executor().run(self.plan(['rust']), self.temp / 'first')
        self.assertEqual(report['status'], 'passed', report)
        self.assertEqual(report['phases'][0]['host_tools_installed'], ['rust'])
        log = (self.temp / 'first/build.log').read_text()
        self.assertTrue(log.startswith('Installing the pinned rust 9.9.9'), log)
        self.assertIn('built', log)
        offline = FakeTool(self.temp / 'offline', URLError('offline'))
        with self.use(offline):
            report = Executor().run(self.plan(['rust']), self.temp / 'second')
            self.assertEqual(Executor().run(self.plan(None), self.temp / 'undeclared')['status'], 'passed')
        self.assertEqual(report['status'], 'failed')
        self.assertIn('Cannot download the pinned rust', report['phases'][0]['error'])
        self.assertIn('Cannot download', (self.temp / 'second/build.log').read_text())
        self.assertEqual(offline.installs, 1)


if __name__ == '__main__':
    unittest.main()
