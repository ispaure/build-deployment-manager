# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Project scripts find the Manager's build helpers with the documented bootstrap."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


def bootstrap():
    text = (ROOT / 'docs/development/project-integration.md').read_text(encoding='utf-8')
    section = text[text.index('### Shared build helpers'):]
    return re.search(r'```python\n(.*?)```', section, re.S).group(1)


class BuildRecipesTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        manager = self.temp / 'build-deployment-manager' / 'Python'
        shutil.copytree(ROOT / 'Python' / 'build_recipes', manager / 'build_recipes')
        self.project = self.temp / 'project'
        (self.project / 'scripts').mkdir(parents=True)
        (self.project / 'build-project.json').write_text('{}')
        (self.project / 'scripts' / 'manager_helpers.py').write_text(bootstrap())
        (self.project / 'scripts' / 'build.py').write_text(
            'import manager_helpers, sys\nrecipes = manager_helpers.load()\n'
            'print(recipes.API_VERSION, recipes.home(), "build_manager" in sys.modules, '
            '"commonUtils" in sys.modules)\n')

    def test_the_bootstrap_finds_the_checkout_beside_the_project_and_imports_nothing_else(self):
        found = subprocess.run([sys.executable, 'scripts/build.py'], cwd=self.project, capture_output=True,
                               text=True, env={key: value for key, value in os.environ.items()
                                               if key not in ('BUILD_MANAGER_HOME', 'PYTHONPATH')})
        self.assertEqual(found.returncode, 0, found.stderr)
        version, home, manager, common = found.stdout.split()
        self.assertEqual((version, Path(home), manager, common),
                         ('1.0', self.temp / 'build-deployment-manager', 'False', 'False'))

    def test_inside_a_run_the_named_manager_wins_and_a_missing_one_says_where_it_looked(self):
        moved = self.temp / 'elsewhere'
        shutil.move(self.temp / 'build-deployment-manager', moved)
        env = {key: value for key, value in os.environ.items() if key not in ('BUILD_MANAGER_HOME', 'PYTHONPATH')}
        missing = subprocess.run([sys.executable, 'scripts/build.py'], cwd=self.project, capture_output=True,
                                 text=True, env=env)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('build helpers are missing at ' + str(self.temp / 'build-deployment-manager' / 'Python'),
                      missing.stderr)
        named = subprocess.run([sys.executable, 'scripts/build.py'], cwd=self.project, capture_output=True,
                               text=True, env=dict(env, BUILD_MANAGER_HOME=str(moved)))
        self.assertEqual(named.returncode, 0, named.stderr)
        self.assertEqual(Path(named.stdout.split()[1]), moved)

    def test_versions_are_major_minor_and_a_newer_minor_or_other_major_fails_early(self):
        sys.path.insert(0, str(ROOT / 'Python'))
        from build_manager.recipes_api import recipes
        module = recipes()
        self.assertTrue(module.compatible('1.0'))
        self.assertFalse(module.compatible('1.1', '1.0'))
        self.assertFalse(module.compatible('2.0', '3.4'))
        with self.assertRaisesRegex(ValueError, 'MAJOR.MINOR'):
            module.compatible('1')
        with self.assertRaisesRegex(RuntimeError, 'needs Manager build helpers 9.0'):
            module.require('9.0')

    def test_build_project_json_can_declare_the_helper_version_it_needs(self):
        sys.path.insert(0, str(ROOT / 'Python'))
        from build_manager.registry import read_project_descriptor
        path = self.project / 'build-project.json'
        path.write_text(json.dumps(dict(schema=1, adapter_api=1, recipes_api='9.0')))
        with self.assertRaisesRegex(ValueError, 'needs Manager build helpers 9.0; this Manager has 1.0'):
            read_project_descriptor(self.project)

    def test_every_run_step_names_the_running_manager(self):
        sys.path.insert(0, str(ROOT / 'Python'))
        from build_manager import Phase
        from build_manager.executor import phase_environment
        environment = phase_environment(Phase('build', ('true',), str(self.project)))
        self.assertEqual(Path(environment['BUILD_MANAGER_HOME']), ROOT)


if __name__ == '__main__':
    unittest.main()
