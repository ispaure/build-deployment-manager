# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""``build-manager init``: lay out a checkout the standard way, writing only files that are missing.

It never overwrites a file, never runs Git or a project command and never downloads anything.
The one change to an existing file is adding the scratch folders to ``.gitignore``. What it
can't do itself, such as adding commonUtils as a submodule, it lists as next steps.
"""
import json
from pathlib import Path
import re

from .project_layout import SCRATCH

KINDS = ('python', 'command')
PACKAGE = re.compile(r'[a-z_][a-z0-9_]*')
# The commonUtils parts the Manager's build helpers load from a project's own copy.
SHARED_PARTS = ('__init__.py', 'LICENSE.md', 'filesystem', 'persistence', 'runtime')
GITIGNORE = '''# Everything temporary or generated: Manager runs, caches, evidence, scratch
/tmp

# Files for this machine only, never committed (a folder, or a link to one kept elsewhere)
/local

# The project environment
.venv/

# Operating system files
.DS_Store
'''

HELPERS = '''"""Find the Manager's build helpers: the running Manager's, else the checkout beside this project."""
import importlib.util
import os
from pathlib import Path
import sys

MINIMUM = '1.0'  # The build helper API this project was written against.


def load():
    home = os.environ.get('BUILD_MANAGER_HOME', '').strip()
    if not home:
        checkout = next((folder for folder in Path(__file__).resolve().parents
                         if (folder / 'build-project.json').is_file()), None)
        if checkout is None:
            raise SystemExit('Run this from inside the project checkout, or set BUILD_MANAGER_HOME.')
        home = checkout.parent / 'build-deployment-manager'
    source = Path(home) / 'src'
    if not (source / 'build_manager' / 'buildkit' / '__init__.py').is_file():
        raise SystemExit(f'The Manager build helpers are missing at {source}. Clone '
                         'build-deployment-manager beside this checkout, or set BUILD_MANAGER_HOME.')
    # A project with its own commonUtils keeps it; otherwise the Manager uses its pinned one.
    own = importlib.util.find_spec('commonUtils') is not None
    # Only this import reads the choice; commands this script starts must not inherit it.
    previous = os.environ.get('BUILD_MANAGER_DEPENDENCIES')
    os.environ['BUILD_MANAGER_DEPENDENCIES'] = previous or ('project' if own else 'manager')
    sys.path.insert(0, str(source))
    try:
        from build_manager import buildkit
    finally:
        sys.path.remove(str(source))  # The package is loaded; the project's own imports stay its own.
        if previous is None:
            os.environ.pop('BUILD_MANAGER_DEPENDENCIES', None)
    buildkit.require(MINIMUM)
    return buildkit
'''

RUNNER = '''"""Run a test folder and write JUnit and JSON reports. The Build Manager's test route calls this.

    python -B tests/run_tests.py tests [--suite ID] [--junit FILE] [--json FILE] [--fail-on-skip]
"""
import argparse
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('directory')
    parser.add_argument('--suite', default='{suite}')
    parser.add_argument('--junit')
    parser.add_argument('--json')
    parser.add_argument('--fail-on-skip', action='store_true')
    options = parser.parse_args(argv)
    for folder in (ROOT, ROOT / 'src', ROOT / 'vendor'):  # tests and manager; the code; commonUtils
        if folder.is_dir() and str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    from manager import manager_helpers
    manager_helpers.load()
    from build_manager import reporting

    directory = Path(options.directory).resolve()
    suite = unittest.TestLoader().discover(str(directory), pattern='test*.py', top_level_dir=str(ROOT))
    start = time.perf_counter()
    with tempfile.TemporaryDirectory() as scratch:
        report = options.junit or str(Path(scratch) / 'junit.xml')
        result = reporting.run_suite(suite, report, options.suite, fail_on_skip=options.fail_on_skip)
    if options.json:
        Path(options.json).parent.mkdir(parents=True, exist_ok=True)
        Path(options.json).write_text(json.dumps({{
            'schema': 1, 'suite': options.suite, 'passed': result['status'] == 'passed',
            'duration': round(time.perf_counter() - start, 3), **result,
        }}, indent=1), encoding='utf-8')
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
'''

FIRST_TEST = '''import unittest


class ImportTests(unittest.TestCase):
    def test_the_package_imports(self):
        import {package}  # noqa: F401


if __name__ == '__main__':
    unittest.main()
'''

PYPROJECT = '''[project]
name = "{distribution}"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = []
'''

DOCS = '''# {name}

| Folder | Holds |
| --- | --- |
| `manager/` | Build, packaging and delivery steps the Build Manager runs |
| `src/` | The project's code |
| `tests/` | Tests; `tests/run_tests.py` runs them for the Build Manager |
| `docs/` | This documentation |
| `vendor/` | Shared libraries, such as `vendor/commonUtils` |
| `local/` | Files for this machine only (ignored) |
| `tmp/` | Runs, caches and scratch (ignored) |
'''


def _slug(name):
    return re.sub(r'[^a-z0-9]+', '_', name.casefold()).strip('_') or 'app'


def _descriptor(root, name, project_id, kind, package, argv):
    source = ['build-project.json', 'manager', 'tests']
    excluded = ['docs']
    if kind == 'python':
        source[1:1] = ['build-tests.json', 'pyproject.toml', 'src']
        # The environment's lock: steps use the live {project}/.venv, so one written later by
        # uv sync only needs to count as known; a step that packages it moves it to the source.
        for lock in ('uv.lock', '.python-version'):
            (source if (root / lock).exists() else excluded).append(lock)
    shared = root / 'vendor' / 'commonUtils'
    if shared.is_dir():
        source.extend(f'vendor/commonUtils/{part}' for part in SHARED_PARTS if (shared / part).exists())
        excluded.append('vendor/commonUtils')
    for optional in ('README.md', 'AGENTS.md'):
        if (root / optional).exists():
            excluded.append(optional)
    check = (argv or ['{project}/.venv/bin/python', '-B', '-c', f'import {package}'])
    operations = {'Check': [dict(id='check', argv=check, effect='test', timeout=300,
                                 **({'cwd': 'src'} if kind == 'python' and not argv else {}))]}
    descriptor = dict(schema=1, adapter_api=1, buildkit_api='1.0', project_id=project_id, name=name,
                      results='tmp/build-manager/runs', test_evidence=['tmp/evidence'], layout=dict(upstream=[]),
                      commands=dict(source=source, operations=operations, excluded=excluded),
                      command_storage=dict(keep=3, age_days=1, keep_completed=2))
    if kind == 'python':
        descriptor['test_suites'] = [dict(id=package, label=f'{name} tests', tier='unit', platforms=['host'],
                                          operations=['Test'])]
        descriptor['test_route'] = dict(
            group='validation', runner=['-B', 'tests/run_tests.py', '{directory}'],
            report_args=['--suite', '{suite}', '--junit', '{junit}', '--json', '{json}'],
            interpreters={'project': {'darwin': '{project}/.venv/bin/python', 'linux': '{project}/.venv/bin/python',
                                      'win32': '{project}/.venv/Scripts/python.exe'}},
            environment={'PYTHONDONTWRITEBYTECODE': '1'}, skipped_tests='fail')
    return descriptor


def _manifest(package):
    return dict(schema=1, suites=[dict(id=package, directory='tests', groups=['validation', package],
                                       interpreter='project', timeout=600)])


def init(root, name, project_id, kind='python', package=None, argv=None):
    """Create the standard folders and starter files in ``root``; returns what was created and kept."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError('Choose an existing project folder.')
    if kind not in KINDS:
        raise ValueError('Choose the python or command kind.')
    if kind == 'command' and not argv:
        raise ValueError('A command project needs --command, the check its Check operation runs.')
    package = package or _slug(name)
    if kind == 'python' and not PACKAGE.fullmatch(package):
        raise ValueError('The package name is a lowercase Python identifier, such as my_app.')
    files = {'manager/__init__.py': '', 'manager/manager_helpers.py': HELPERS,
             'tests/__init__.py': '', 'docs/docs.md': DOCS.format(name=name)}
    if kind == 'python':
        files.update({f'src/{package}/__init__.py': f'"""{name}."""\n',
                      'tests/run_tests.py': RUNNER.format(suite=package),
                      f'tests/test_{package}.py': FIRST_TEST.format(package=package),
                      'pyproject.toml': PYPROJECT.format(distribution=package.replace('_', '-')),
                      'build-tests.json': json.dumps(_manifest(package), indent=2) + '\n'})
    created, kept = [], []
    descriptor = _descriptor(root, name, project_id, kind, package, argv)
    from .command_project import normalize
    normalize(descriptor)
    files['build-project.json'] = json.dumps(descriptor, indent=2) + '\n'
    for folder in ('local', 'tmp'):
        (root / folder).mkdir(exist_ok=True)
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open('x', encoding='utf-8') as stream:  # never overwrite, nor follow a dangling link
                stream.write(text)
            created.append(relative)
        except FileExistsError:
            kept.append(relative)
    ignore = root / '.gitignore'
    if not ignore.exists():
        ignore.write_text(GITIGNORE, encoding='utf-8')
        created.append('.gitignore')
    else:
        text = ignore.read_text(encoding='utf-8')
        lines = {line.strip() for line in text.splitlines()}
        missing = [f'/{folder}' for folder in SCRATCH if not {f'/{folder}/', f'{folder}/', f'/{folder}'} & lines]
        if missing:
            with ignore.open('a', encoding='utf-8') as stream:
                stream.write(('' if not text or text.endswith('\n') else '\n') + '\n'.join(missing) + '\n')
            created.append('.gitignore: ' + ', '.join(missing))
    steps = []
    if not (root / 'vendor' / 'commonUtils').is_dir():
        steps.append('To use commonUtils, add it as a submodule at vendor/commonUtils, then run init again '
                     'or add its folders to commands.source.')
    if kind == 'python':
        steps.append('Create the project environment: uv sync (it writes .venv/ and uv.lock).')
    if 'build-project.json' in kept:
        steps.append('build-project.json was kept; compare it with the layout through check-project.')
    steps.append('Register the project (build-manager add PATH), then run build-manager check-project --strict.')
    return dict(status='created' if created else 'unchanged', root=str(root), created=created, kept=kept,
                next=steps)
