# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""build-manager init: the standard layout, written without overwriting anything."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from build_manager import project_layout
from build_manager.project_init import init
from build_manager.registry import read_project_descriptor


def git(root, *arguments):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *arguments], cwd=root,
                   check=True, capture_output=True)


class ProjectInitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / 'new project'
        self.root.mkdir()

    def test_a_python_project_gets_the_layout_and_passes_the_layout_check(self):
        (self.root / 'vendor' / 'commonUtils' / 'runtime').mkdir(parents=True)
        (self.root / 'vendor' / 'commonUtils' / '__init__.py').touch()
        result = init(self.root, 'Card Maker', 'org.example.cards')
        self.assertIn('src/card_maker/__init__.py', result['created'])
        self.assertIn('.gitignore', result['created'])
        descriptor = read_project_descriptor(self.root)[0]
        self.assertEqual((descriptor['name'], descriptor['project_id']), ('Card Maker', 'org.example.cards'))
        self.assertIn('uv.lock', descriptor['commands']['excluded'])  # until uv sync writes it
        source = descriptor['commands']['source']
        self.assertEqual(source[0], 'build-project.json')
        self.assertIn('vendor/commonUtils/runtime', source)
        self.assertNotIn('vendor/commonUtils/persistence', source)  # only parts that exist
        self.assertEqual(descriptor['test_route']['runner'], ['-B', 'tests/run_tests.py', '{directory}'])
        self.assertFalse(any('submodule' in step for step in result['next']))
        git(self.root, 'init', '-q')
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-qm', 'scaffold')
        self.assertEqual(project_layout.check(self.root, descriptor), [])
        # The starter test imports the package, as the runner's import path has it.
        found = subprocess.run([sys.executable, '-B', '-c', 'import sys; sys.path.insert(0, "src"); import card_maker'],
                               cwd=self.root, capture_output=True, text=True)
        self.assertEqual(found.returncode, 0, found.stderr)

    def test_existing_files_are_kept_and_gitignore_only_gains_the_scratch_folders(self):
        (self.root / 'docs').mkdir()
        (self.root / 'docs' / 'docs.md').write_text('# Mine\n')
        (self.root / '.gitignore').write_text('/build/\ntmp/')
        result = init(self.root, 'Tool', 'org.example.tool', package='tool')
        self.assertIn('docs/docs.md', result['kept'])
        self.assertEqual((self.root / 'docs' / 'docs.md').read_text(), '# Mine\n')
        self.assertEqual((self.root / '.gitignore').read_text(), '/build/\ntmp/\n/local/\n')
        self.assertTrue(any('submodule' in step for step in result['next']))
        again = init(self.root, 'Tool', 'org.example.tool', package='tool')
        self.assertEqual((again['status'], again['created']), ('unchanged', []))
        self.assertTrue(any('build-project.json was kept' in step for step in again['next']))

    def test_a_command_project_runs_its_own_check(self):
        result = init(self.root, 'Widget', 'org.example.widget', kind='command', argv=['npm', 'test'])
        descriptor = json.loads((self.root / 'build-project.json').read_text())
        self.assertEqual(descriptor['commands']['operations']['Check'][0]['argv'], ['npm', 'test'])
        self.assertNotIn('test_route', descriptor)
        self.assertNotIn('pyproject.toml', result['created'])
        for wrong in (dict(kind='command'), dict(kind='other'), dict(package='Not-A-Package')):
            with self.subTest(**wrong), self.assertRaises(ValueError):
                init(self.root, 'Widget', 'org.example.widget', **wrong)

    def test_the_cli_scaffolds_without_running_the_command(self):
        marker = self.root / 'executed'
        found = subprocess.run([sys.executable, '-m', 'build_manager.cli', 'init', str(self.root), '--kind', 'command',
                                '--name', 'CLI', '--project-id', 'org.example.cli', '--command', sys.executable, '-c',
                                f"open({str(marker)!r}, 'w').close()"], capture_output=True, text=True)
        self.assertEqual(found.returncode, 0, found.stdout + found.stderr)
        result = json.loads(found.stdout.strip().splitlines()[-1])
        self.assertIn('build-project.json', result['created'])
        self.assertFalse(marker.exists())


if __name__ == '__main__':
    unittest.main()
