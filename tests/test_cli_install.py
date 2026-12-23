# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The build-manager command on PATH: detecting a stale install and writing a wrapper for this Manager."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import cli_install


@unittest.skipIf(os.name == 'nt', 'The wrapper is a POSIX shell script')
class CliInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        # Run the module, so the wrapper reaches this test's Manager source through PYTHONPATH.
        self.enterContext(mock.patch.object(cli_install, 'target',
                                            return_value=[sys.executable, '-m', 'build_manager.cli']))
        self.enterContext(mock.patch.dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))

    def script(self, folder, body):
        path = self.temp / folder / 'build-manager'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)
        return path

    def test_a_wrapper_runs_this_manager_and_replaces_only_its_own_file(self):
        folder = self.temp / 'bin'
        with mock.patch.dict(os.environ, PATH=str(folder)):
            result = cli_install.install(folder, confirmed=True)
            self.assertTrue(result['ready'], result)
            self.assertTrue(result['on_path'])
            self.assertEqual(result['path_cli']['runs'], str(cli_install.SOURCE))
            # Writing it again replaces the Manager's own wrapper.
            self.assertTrue(cli_install.install(folder, confirmed=True)['ready'])
        with self.assertRaisesRegex(ValueError, 'confirm'):
            cli_install.install(folder)
        foreign = self.script('other', 'echo mine')
        with self.assertRaisesRegex(ValueError, 'not written by the Manager'):
            cli_install.install(foreign.parent, confirmed=True)
        self.assertEqual(foreign.read_text(), '#!/bin/sh\necho mine\n')

    def test_a_wrapper_off_path_or_behind_another_install_is_reported(self):
        folder = self.temp / 'bin'
        earlier = self.script('shims', 'echo "ModuleNotFoundError: No module named build_manager" >&2; exit 1')
        with mock.patch.dict(os.environ, PATH=str(earlier.parent) + os.pathsep + str(folder)):
            result = cli_install.install(folder, confirmed=True)
        self.assertFalse(result['ready'])
        self.assertIn('earlier PATH entry wins', result['message'])
        self.assertIn('pip uninstall -y build-deployment-manager', result['message'])
        with mock.patch.dict(os.environ, PATH=str(self.temp / 'elsewhere')):
            self.assertIn('not on PATH', cli_install.install(folder, confirmed=True)['message'])

    def test_status_names_a_broken_or_different_install(self):
        broken = self.script('broken', 'echo "No module named build_manager" >&2; exit 1')
        row = cli_install.status(str(broken.parent))
        self.assertFalse(row['ready'])
        self.assertIn('does not run: No module named build_manager', row['message'])
        other = self.script('other', 'echo \'' + json.dumps(dict(source='/elsewhere/Python', python='python')) + '\'')
        row = cli_install.status(str(other.parent))
        self.assertFalse(row['ready'])
        self.assertIn('runs another Manager, /elsewhere/Python', row['message'])
        self.assertIn('No build-manager on PATH', cli_install.status(str(self.temp / 'empty'))['message'])

    def test_shared_tooling_flags_a_broken_command_but_not_an_absent_one(self):
        from build_manager import host_tools
        broken = self.script('broken', 'echo "No module named build_manager" >&2; exit 1')
        with mock.patch.dict(os.environ, PATH=str(self.temp / 'empty')):
            report = host_tools.status()
        self.assertFalse(report['path_cli']['found'])
        self.assertNotIn('build-manager', report['message'])
        with mock.patch.dict(os.environ, PATH=str(broken.parent)):
            report = host_tools.status()
        self.assertIn('does not run', report['message'])


if __name__ == '__main__':
    unittest.main()
