# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""check-project's layout findings, from Git's file lists, and where steps keep tool caches."""
import json
import os
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import project_layout
from build_manager.executor import cache_environment


def git(root, *arguments):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *arguments], cwd=root,
                   check=True, capture_output=True)


class ProjectLayoutTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / 'project'
        self.root.mkdir()
        git(self.root, 'init', '-q')

    def write(self, path, text=''):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self):
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-qm', 'fixture')

    def codes(self, descriptor=None):
        return {row['code']: row['paths'] for row in project_layout.check(self.root, descriptor or {})}

    def standard(self):
        self.write('.gitignore', '/tmp/\n/local/\n/.venv/\n')
        self.write('manager/build.py', 'print(1)\n')
        self.write('src/app/__init__.py')
        self.write('tests/test_app.py', 'import unittest\n')
        self.write('docs/docs.md', '# Docs\n')
        self.write('vendor/commonUtils/__init__.py')
        return dict(commands=dict(source=['manager', 'src'], operations={
            'Build': [dict(id='build', effect='build', argv=['{project}/.venv/bin/python', 'manager/build.py'])],
            'Test': [dict(id='smoke', effect='test', argv=['python3', 'src/launch.py'])]}))

    def test_a_standard_checkout_has_no_findings(self):
        descriptor = self.standard()
        self.commit()
        (self.root / 'tmp' / 'build-manager').mkdir(parents=True)
        (self.root / 'local').mkdir()
        self.assertEqual(self.codes(descriptor), {})

    def test_each_departure_from_the_layout_is_named(self):
        descriptor = self.standard()
        self.write('.gitignore', '/.venv/\n')
        self.write('tmp/notes.txt', 'tracked scratch')
        self.write('scripts/release.sh', 'echo\n')
        self.write('Python/commonUtils/__init__.py')
        self.write('tool_pkg/__init__.py')
        self.write('signing/AuthKey_ABC.p8', 'never read')
        self.write('tests/test_repo.py', 'ROOT = Path(__file__).resolve().parents[1]\n'
                   'rules = (ROOT / ".gitignore").read_text()\nassertNotIn(".git", parts)\n')
        descriptor['commands']['operations']['Release'] = [dict(id='release', effect='build',
                                                               argv=['bash', '{project}/scripts/release.sh'])]
        self.commit()
        (self.root / 'work').mkdir()
        (self.root / 'work' / 'build.log').write_text('scratch')
        (self.root / '.pytest_cache').mkdir()
        codes = self.codes(descriptor)
        self.assertEqual(codes['scratch_not_ignored'], ['local/', 'tmp/'])
        self.assertEqual(codes['tracked_scratch'], ['tmp/notes.txt'])
        self.assertEqual(codes['stray_folders'], ['work'])
        self.assertEqual(codes['root_caches'], ['.pytest_cache'])
        self.assertEqual(codes['steps_outside_manager'], ['Release / release: scripts/release.sh'])
        self.assertEqual(codes['secret_names'], ['signing/AuthKey_ABC.p8'])
        self.assertEqual(codes['shared_library_location'], ['Python/commonUtils'])
        self.assertEqual(codes['python_outside_src'], ['Python/', 'tool_pkg/'])
        self.assertEqual(codes['checkout_only_reads'], ['tests/test_repo.py'])
        descriptor['commands']['source'] += ['.gitignore', 'docs/.gitattributes']
        self.assertEqual(self.codes(descriptor)['git_files_in_source'], ['.gitignore', 'docs/.gitattributes'])

    def test_a_local_folder_kept_elsewhere_through_a_link_needs_a_pattern_without_the_slash(self):
        descriptor = self.standard()
        self.write('.gitignore', '/tmp/\n/local/\n')  # a trailing slash matches only a real folder
        self.commit()
        elsewhere = self.root.parent / (self.root.name + '-kept')
        elsewhere.mkdir()
        self.addCleanup(elsewhere.rmdir)
        (self.root / 'local').symlink_to(elsewhere)
        self.assertEqual(self.codes(descriptor).get('scratch_not_ignored'), ['local/'])
        self.write('.gitignore', '/tmp/\n/local\n')
        self.assertEqual(self.codes(descriptor), {})

    def test_upstream_folders_and_root_files_are_left_alone(self):
        descriptor = self.standard()
        self.write('engine/__init__.py')
        self.write('engine/tools/build.sh', 'echo\n')
        self.write('BUILD.md', '# Upstream\n')
        descriptor['layout'] = {'upstream': ['engine', 'BUILD.md']}
        descriptor['commands']['operations']['Engine'] = [dict(id='engine', effect='build',
                                                              argv=['bash', 'engine/tools/build.sh'])]
        self.commit()
        self.assertEqual(self.codes(descriptor), {})
        project_layout.validate(descriptor['layout'])
        for wrong in ({'upstream': ['/abs']}, {'upstream': ['../out']}, {'upstream': ['tmp']}, {'other': []},
                      {'upstream': ['a', 'a']}, {'upstream': ['manager']}, {'upstream': ['vendor/']},
                      {'upstream': ['local']}):
            with self.assertRaisesRegex(ValueError, 'layout'):
                project_layout.validate(wrong)

    def test_an_upstream_may_own_standard_folders_and_the_port_may_add_files_inside(self):
        descriptor = self.standard()
        # Upstream's C++ in src/, its own tests and docs; the port adds files beside them.
        self.write('src/engine/main.cpp', 'int main() {}\n')
        self.write('src/ports/__init__.py')
        self.write('tests/upstream_test.py', 'rules = (ROOT / ".gitignore").read_text()\n')
        self.write('docs/upstream.md', '# Upstream\n')
        self.write('build/ios_package.py', 'print(1)\n')
        descriptor['layout'] = {'upstream': ['src', 'tests', 'docs', 'build']}
        descriptor['commands']['operations']['Port'] = [dict(id='port', effect='build',
                                                            argv=['python3', 'build/ios_package.py'])]
        project_layout.validate(descriptor['layout'])
        self.commit()
        self.assertEqual(self.codes(descriptor), {})

    def test_a_package_shipped_at_the_root_may_keep_commonutils_inside_it(self):
        # An add-on whose archive root is the package: __init__.py and subpackages at the top.
        descriptor = self.standard()
        (self.root / 'vendor' / 'commonUtils' / '__init__.py').unlink()
        self.write('__init__.py', 'bl_info = {}\n')
        self.write('operators/__init__.py')
        self.write('Lib/__init__.py')
        self.write('Lib/commonUtils/__init__.py')
        self.write('Lib/commonUtils/tests/test_copy.py', 'rules = (ROOT / ".gitignore").read_text()\n')
        self.write('Python/tool/__init__.py')
        self.commit()
        flagged = self.codes(descriptor)
        self.assertEqual(flagged['python_outside_src'], ['Lib/', 'Python/', 'operators/'])
        self.assertEqual(flagged['shared_library_location'], ['Lib/commonUtils'])
        descriptor['layout'] = {'package_root': '.', 'commonutils': 'Lib/commonUtils'}
        project_layout.validate(descriptor['layout'])
        # Only the root packages and the named commonUtils are exempt; Python/ is still reported.
        self.assertEqual(self.codes(descriptor), {'python_outside_src': ['Python/']})
        for wrong in ({'package_root': 'src'}, {'commonutils': '/abs/commonUtils'}, {'commonutils': 'Lib/shared'},
                      {'commonutils': '../commonUtils'}):
            with self.subTest(layout=wrong), self.assertRaisesRegex(ValueError, 'layout'):
                project_layout.validate(wrong)

    def test_only_reads_of_the_checkout_itself_count_not_fixture_repositories(self):
        reaches = project_layout._reaches_checkout
        fixture = '''
class T:
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / '.git').mkdir()
        source = self.root / 'source'
        (source / '.gitattributes').write_text('* text')
        subprocess.run(['git', 'check-ignore', 'x'], cwd=self.root)
        subprocess.run(['git', '-C', str(source), 'check-ignore', 'x'])
'''
        self.assertFalse(reaches(fixture))
        for reading in ('ROOT = Path(__file__).resolve().parents[1]\n(ROOT / "docs" / ".gitignore").read_text()',
                        'HERE = os.path.dirname(__file__)\nTOP = os.path.dirname(HERE)\n'
                        'open(os.path.join(TOP, ".gitmodules"))',
                        'class T:\n    def setUp(self):\n        self.checkout = Path(__file__).parents[1]\n'
                        '    def test(self):\n        (self.checkout / ".gitattributes").read_text()',
                        '(Path.cwd() / ".gitignore").exists()',
                        'subprocess.run(["git", "check-ignore", "-q", "tmp/x"])',
                        'ROOT = Path(__file__).parent\nsubprocess.run(["git", "check-ignore", "x"], cwd=ROOT)'):
            with self.subTest(reading=reading):
                self.assertTrue(reaches(reading))
        self.assertFalse(reaches('this is not python ('))

    def test_outside_a_git_work_tree_nothing_is_reported(self):
        plain = self.root.parent / 'plain'
        plain.mkdir()
        self.assertEqual(project_layout.check(plain, {}), [])

    def test_steps_keep_tool_caches_under_the_projects_tmp(self):
        workspace = self.root / 'tmp' / 'build-manager' / 'runs' / 'prepared-1'
        self.enterContext(mock.patch.dict(os.environ, {'PYTEST_ADDOPTS': '-q'}))
        values = cache_environment(workspace)
        caches = self.root / 'tmp' / 'caches'
        self.assertEqual(values['PYTHONPYCACHEPREFIX'], str(caches / 'pycache'))
        self.assertEqual(values['RUFF_CACHE_DIR'], str(caches / 'ruff-cache'))
        self.assertEqual(shlex.split(values['PYTEST_ADDOPTS']), ['-q', '-o', f'cache_dir={caches / "pytest-cache"}'])
        os.environ['PYTEST_ADDOPTS'] = '-o cache_dir=/elsewhere'
        self.assertNotIn('PYTEST_ADDOPTS', cache_environment(workspace))
        # A run kept outside tmp/build-manager keeps them beside its workspace.
        other = self.root.parent / 'results' / 'run'
        self.assertEqual(cache_environment(other)['MYPY_CACHE_DIR'], str(other.parent / 'caches' / 'mypy-cache'))


class DescriptorTests(unittest.TestCase):
    def test_build_project_json_validates_layout_and_project_inputs(self):
        from build_manager.registry import read_project_descriptor
        with TemporaryDirectory() as folder:
            root = Path(folder)
            base = dict(schema=1, adapter_api=1, project_id='org.example.layout', name='Layout',
                        commands=dict(source=['manager'], operations={'Check': [dict(id='check', argv=['true'])]}))
            (root / 'build-project.json').write_text(json.dumps(dict(base, layout={'upstream': ['/abs']})))
            with self.assertRaisesRegex(ValueError, 'layout.upstream'):
                read_project_descriptor(root)
            base['commands']['project_inputs'] = ['../outside']
            (root / 'build-project.json').write_text(json.dumps(base))
            with self.assertRaisesRegex(ValueError, 'project_inputs'):
                read_project_descriptor(root)


if __name__ == '__main__':
    unittest.main()
