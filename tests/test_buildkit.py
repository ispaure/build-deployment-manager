# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Project scripts find the Manager's build helpers with the documented bootstrap."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from build_manager import buildkit

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = '''import manager_helpers, sys
kit = manager_helpers.load()
import commonUtils
from pathlib import Path
import os
beside = str(Path(__file__).resolve().parents[2])  # The folder holding the project and the Manager it found.
print(kit.API_VERSION, kit.home(), any(p.startswith(beside) and 'deployment-manager' in p for p in sys.path),
      commonUtils.__file__, os.environ.get('BUILD_MANAGER_DEPENDENCIES', 'unset'))
'''


def bootstrap():
    text = (ROOT / 'docs/development/project-integration.md').read_text(encoding='utf-8')
    section = text[text.index('### Shared build helpers'):]
    return re.findall(r'```python\n(.*?)```', section, re.S)[0]


class BuildkitTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.temp / 'project'
        (self.project / 'scripts').mkdir(parents=True)
        (self.project / 'build-project.json').write_text('{}')
        (self.project / 'scripts' / 'manager_helpers.py').write_text(bootstrap())
        (self.project / 'scripts' / 'build.py').write_text(SCRIPT)
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ('BUILD_MANAGER_HOME', 'PYTHONPATH', 'BUILD_MANAGER_DEPENDENCIES')}

    def run_script(self, **environment):
        return subprocess.run([sys.executable, 'scripts/build.py'], cwd=self.project, capture_output=True,
                              text=True, env=dict(self.env, **environment))

    def test_the_bootstrap_finds_the_checkout_beside_the_project_and_leaves_sys_path_alone(self):
        (self.temp / 'build-deployment-manager').symlink_to(ROOT)
        found = self.run_script()
        self.assertEqual(found.returncode, 0, found.stderr)
        version, home, on_path, common, dependencies = found.stdout.split()
        self.assertEqual((version, Path(home), on_path), (buildkit.API_VERSION, ROOT, 'False'))
        # Commands the script starts, such as $BUILD_MANAGER_CLI, never inherit the import's choice.
        self.assertEqual(dependencies, 'unset')
        # A project with no commonUtils of its own gets the Manager's pinned one.
        self.assertTrue(Path(common).is_relative_to(ROOT / 'vendor' / 'commonUtils'), common)

    def test_a_project_with_its_own_commonutils_keeps_it(self):
        (self.temp / 'build-deployment-manager').symlink_to(ROOT)
        own = self.project / 'vendor' / 'commonUtils'
        own.mkdir(parents=True)
        (own / '__init__.py').write_text('')
        found = self.run_script(PYTHONPATH=str(self.project / 'vendor'))
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual(Path(found.stdout.split()[3]), own / '__init__.py')
        self.assertEqual(found.stdout.split()[4], 'unset')
        # A choice the caller made stays.
        chosen = self.run_script(PYTHONPATH=str(self.project / 'vendor'), BUILD_MANAGER_DEPENDENCIES='project')
        self.assertEqual(chosen.stdout.split()[4], 'project', chosen.stderr)

    def test_a_manager_checkout_in_the_older_python_folder_layout_still_loads(self):
        legacy = self.temp / 'build-deployment-manager'
        (legacy / 'Python').mkdir(parents=True)
        (legacy / 'Python' / 'build_manager').symlink_to(ROOT / 'src' / 'build_manager')
        found = self.run_script()
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual(found.stdout.split()[:3], [buildkit.API_VERSION, str(ROOT), 'False'])

    def test_inside_a_run_the_named_manager_wins_and_a_missing_one_says_where_it_looked(self):
        missing = self.run_script()
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('build helpers are missing at ' + str(self.temp / 'build-deployment-manager' / 'src'),
                      missing.stderr)
        named = self.run_script(BUILD_MANAGER_HOME=str(ROOT))
        self.assertEqual(named.returncode, 0, named.stderr)
        self.assertEqual(Path(named.stdout.split()[1]), ROOT)

    def test_versions_are_major_minor_and_a_newer_minor_or_other_major_fails_early(self):
        from build_manager import buildkit
        self.assertTrue(buildkit.compatible('1.0'))
        self.assertFalse(buildkit.compatible('1.1', '1.0'))
        self.assertFalse(buildkit.compatible('2.0', '3.4'))
        with self.assertRaisesRegex(ValueError, 'MAJOR.MINOR'):
            buildkit.compatible('1')
        with self.assertRaisesRegex(RuntimeError, 'needs Manager build helpers 9.0.*Update the Manager checkout'):
            buildkit.require('9.0')
        self.assertIn('Update the project', buildkit.mismatch('0.9'))

    def test_build_project_json_can_declare_the_helper_version_it_needs(self):
        from build_manager.registry import read_project_descriptor
        (self.project / 'build-project.json').write_text(json.dumps(dict(schema=1, adapter_api=1, buildkit_api='9.0')))
        with self.assertRaisesRegex(ValueError, 'needs Manager build helpers 9.0'):
            read_project_descriptor(self.project)

    def test_every_run_step_names_the_running_manager_and_its_interpreter(self):
        from build_manager import Phase
        from build_manager.executor import phase_environment
        environment = phase_environment(Phase('build', ('true',), str(self.project)))
        self.assertEqual(Path(environment['BUILD_MANAGER_HOME']), ROOT)
        self.assertEqual(environment['BUILD_MANAGER_PYTHON'], sys.executable)


if __name__ == '__main__':
    unittest.main()
