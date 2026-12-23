# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Undefined names in command steps' Python are reported before a run reaches them."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from build_manager.bridge import ProjectBridge
from build_manager.onboarding import probe_adapter, scaffold
from build_manager.registry import Registry
from build_manager.step_names import check_operations, step_files, undefined_names

TOOLING = '''import json, subprocess
from pathlib import Path
from .shared import stamp


def build(genre, output):
    (output / f"build-info-{kind}.json").write_text(json.dumps({"kind": genre}))


def main(action, output):
    try:
        build(action, Path(output))
    except subprocess.CalledProcessError as error:
        raise SystemExit(mesage)
'''


class UndefinedNameTests(unittest.TestCase):
    def test_a_misnamed_argument_and_an_error_branch_typo_are_found(self):
        self.assertEqual(undefined_names(TOOLING), [(7, 'build', 'kind'), (14, 'main', 'mesage')])

    def test_defined_globals_comprehensions_and_closures_are_not_reported(self):
        source = ('import os\nCOUNT = 0\n\ndef bump():\n    global COUNT\n    COUNT += 1\n\n'
                  'def outer(a):\n    b = 2\n    def inner():\n        return [os.sep + str(b) + x for x in a]\n'
                  '    return inner, __file__, print\n\nclass Tool:\n    size = len(os.sep)\n')
        self.assertEqual(undefined_names(source), [])

    def test_modules_that_can_define_names_dynamically_are_skipped(self):
        for prefix in ('from os.path import *\n', 'globals()["kind"] = 1\n', 'def __getattr__(name):\n    return 1\n'):
            self.assertIsNone(undefined_names(prefix + 'def f():\n    return kind\n'), prefix)
        self.assertIsNone(undefined_names('def broken(:\n'))


class StepFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'project'
        package = self.root / 'Python/tooling'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text('')
        (package / 'ios.py').write_text(TOOLING)
        (package / 'shared.py').write_text('def stamp():\n    return revison\n')
        (self.root / 'scripts').mkdir()
        (self.root / 'scripts/check.py').write_text('import sys\nprint(sys.argv)\n')
        self.module = dict(id='device', argv=['{project}/.venv/bin/python', '-m', 'tooling.ios', 'device', '{output}'],
                           cwd='Python')
        self.script = dict(id='check', argv=['python3', 'scripts/check.py'])

    def test_a_module_step_reads_its_module_and_the_project_modules_it_imports(self):
        names = sorted(path.name for path in step_files(self.module, self.root))
        self.assertEqual(names, ['__init__.py', 'ios.py', 'shared.py'])
        self.assertEqual([path.name for path in step_files(self.script, self.root)], ['check.py'])
        self.assertEqual(step_files(dict(id='inline', argv=['python3', '-c', 'kind']), self.root), [])
        self.assertEqual(step_files(dict(id='shell', argv=['/bin/sh', 'build.sh']), self.root), [])

    def test_operations_report_each_name_with_its_file_and_line(self):
        descriptor = dict(commands=dict(operations={'Build Device': [self.module], 'Check': [self.script]}))
        self.assertEqual(check_operations(self.root, descriptor), {'Build Device': [
            'Python/tooling/ios.py:7 build: kind', 'Python/tooling/ios.py:14 main: mesage',
            'Python/tooling/shared.py:2 stamp: revison']})


class CommandProjectWarningTests(unittest.TestCase):
    def test_plans_and_check_project_warn_but_do_not_refuse(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve() / 'project'
            root.mkdir()
            (root / 'tool.py').write_text('def main(genre):\n    return kind\n\nmain(1) if False else None\n')
            scaffold(root, 'Example', 'org.example.names', [sys.executable, '-c', 'pass'])
            path = root / 'build-project.json'
            data = json.loads(path.read_text())
            data['commands']['source'] = ['tool.py']
            data['commands']['operations']['Check'][0]['argv'] = [sys.executable, 'tool.py']
            path.write_text(json.dumps(data))
            registry = Registry(Path(temp) / 'registry')
            bridge = ProjectBridge(registry, registry.add(root))
            plan = bridge.make_plan('Check', 'host', 'Local')
            self.assertEqual(plan.source['undefined_names'], ['tool.py:2 main: kind'])
            result = probe_adapter(registry)
            # A warning, not a failure: --strict turns it into exit status 1.
            self.assertEqual(result['status'], 'passed_with_warnings')
            self.assertEqual(result['undefined_names'], {'Check': ['tool.py:2 main: kind']})
            self.assertIn('undefined names', result['message'])
            # Each prepared plan lists its steps' work classes and where each came from.
            rows = [row for check in result['plans'] for row in check.get('work_classes', ())]
            self.assertTrue(rows)
            self.assertTrue(all(set(row) == {'step', 'work_class', 'source'} for row in rows), rows)
            from build_manager.review_presentation import undefined_names_warning
            self.assertIn('tool.py:2 main: kind', undefined_names_warning(plan.source['undefined_names']))


if __name__ == '__main__':
    unittest.main()
