# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Opt-in Manager test route: registration, Test plans, build and journey gates."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from build_manager import Executor, Plan
from build_manager.bridge import ProjectBridge
from build_manager.journeys import validate_plan
from build_manager.registry import Registry, read_project_descriptor
from build_manager.test_manifest import build_test_phases
from build_manager.test_results import read_junit

EXAMPLE = Path(__file__).resolve().parent / 'fixtures/testing_project'
PYTHON = '.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python'

# A stdlib-only project runner: discovers one directory and writes JUnit plus JSON.
RUNNER = r'''import argparse, json, os, sys, unittest
from pathlib import Path
from xml.sax.saxutils import quoteattr
parser = argparse.ArgumentParser()
parser.add_argument('directory'); parser.add_argument('--profile'); parser.add_argument('--mode')
parser.add_argument('--suite', required=True); parser.add_argument('--junit', required=True)
parser.add_argument('--json', required=True)
args = parser.parse_args()
sys.path.insert(0, str(Path.cwd()))
suite = unittest.defaultTestLoader.discover(args.directory, top_level_dir=args.directory)
def flatten(value):
    for item in value:
        yield from flatten(item) if isinstance(item, unittest.TestSuite) else (item,)
tests = list(flatten(suite))
result = unittest.TestResult()
suite.run(result)
failed = {test.id(): str(error)[-500:] for test, error in result.failures + result.errors}
cases = [dict(name=test.id().rsplit('.', 1)[-1], classname=test.id().rsplit('.', 1)[0],
              status='failed' if test.id() in failed else 'passed') for test in tests]
lines = ['<testsuite name=%s tests="%d" failures="%d">' % (quoteattr(args.suite), len(cases), len(failed))]
for case in cases:
    body = '<failure message="failed"/>' if case['status'] == 'failed' else ''
    lines.append('<testcase classname=%s name=%s time="0">%s</testcase>' % (
        quoteattr(case['classname']), quoteattr(case['name']), body))
lines.append('</testsuite>')
Path(args.junit).write_text('\n'.join(lines))
Path(args.json).write_text(json.dumps(dict(schema=1, suite=args.suite, cases=cases,
    environment=os.environ.get('ROUTE_FIXTURE', ''))))
raise SystemExit(1 if failed else 0)
'''

# Source-only checker: labels in --check, one JSON inventory with --inventory.
CHECKER = r'''import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent
files = sorted(p.relative_to(ROOT).as_posix() for d in ('tests', 'checks')
               for p in (ROOT / d).rglob('test*.py'))
if '--inventory' in sys.argv:
    print(json.dumps(dict(schema=1, files=[dict(path=name) for name in files])))
else:
    missing = [name for name in files if 'TEST_STAGE' not in (ROOT / name).read_text()]
    if missing:
        print('Unlabelled tests: ' + ', '.join(missing), file=sys.stderr)
        raise SystemExit(1)
'''

MANAGER_CHECK = '''TEST_STAGE = 'regression'
import unittest


class ManagerImportTests(unittest.TestCase):
    def test_running_manager_modules_import(self):
        from build_manager.test_manifest import build_test_phases
        self.assertTrue(callable(build_test_phases))
'''

# A bridge that never imports the Manager: it records each request and
# returns fixed plans, so tests see exactly what the Manager added.
BRIDGE = r'''import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent
request = json.load(sys.stdin)
with (ROOT / 'requests.jsonl').open('a') as stream:
    stream.write(json.dumps(request) + '\n')
values = request['values']
workspace = ROOT / 'adapter-workspace'
workspace.mkdir(exist_ok=True)
python = sys.executable
def phase(id, **extra):
    return dict(dict(id=id, argv=[python, '-c', 'pass'], cwd=str(ROOT)), **extra)
if request['action'] == 'plan' and values['operation'] == 'Build':
    result = dict(project='Route fixture', operation='Build', source={'adapter': 'build capture'},
        workspace=str(workspace), backend='Local', effect='build', phases=[
            phase('compile', kind='build', effect='build'),
            phase('package', kind='build', effect='build', dependencies=['compile']),
            phase('cleanup', always=True, required=False)])
elif request['action'] == 'plan' and values['operation'] == 'Test':
    result = dict(project='Route fixture', operation='Test', source={'adapter': 'own tests'},
        workspace=str(workspace), backend='Local', phases=[phase('adapter-tests')])
elif request['action'] == 'journey_plan':
    result = dict(project='Route fixture', operation='Deliver', source={'adapter': 'journey'},
        workspace=str(workspace), backend='Local', effect='deploy', phases=[
            phase('compile', kind='build', effect='build'),
            phase('host-check', effect='test', dependencies=['compile']),
            phase('install', effect='deploy', dependencies=['host-check'])],
        journey=dict(schema=1, goal='deliver', platforms={'host': ['host-check']},
            destinations={'device': dict(identity='device:fixture', steps=['install'])}))
else:
    raise SystemExit('unsupported fixture action')
print(json.dumps(dict(schema=1, result=result)))
'''

ROUTE = dict(group='validation', runner=['run_tests.py', '{directory}'],
             report_args=['--suite', '{suite}', '--junit', '{junit}', '--json', '{json}'],
             interpreters={'project': PYTHON, 'manager': '@manager'},
             environment={'ROUTE_FIXTURE': 'toga_dummy'},
             inventory={'command': ['check_tests.py', '--inventory'], 'interpreter': 'project'})
SOURCE = ['labels.py', 'tests', 'checks', 'build-tests.json', 'check_tests.py', 'run_tests.py']
SUITES = [dict(id='labels', label='Display-name unit tests', tier='unit', platforms=['host'], operations=['Test']),
          dict(id='manager-checks', label='Manager imports', tier='contracts', platforms=['host'], operations=['Test'])]


class TestRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = TemporaryDirectory()
        cls.venv = Path(cls.shared.name) / 'venv'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(cls.venv)], check=True, timeout=120)

    @classmethod
    def tearDownClass(cls):
        cls.shared.cleanup()

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'project'
        shutil.copytree(EXAMPLE, self.root, ignore=shutil.ignore_patterns(
            '.venv', 'test-results', '__pycache__', 'bridge.py', 'build-project.json'))
        (self.root / '.venv').symlink_to(self.venv, target_is_directory=True)
        labels = self.root / 'tests/test_labels.py'
        labels.write_text("TEST_STAGE = 'smoke'\n" + labels.read_text())
        (self.root / 'checks').mkdir()
        (self.root / 'checks/test_manager_import.py').write_text(MANAGER_CHECK)
        (self.root / 'run_tests.py').write_text(RUNNER)
        (self.root / 'check_tests.py').write_text(CHECKER)
        (self.root / 'build-tests.json').write_text(json.dumps(dict(schema=1, suites=[
            dict(id='labels', directory='tests', groups=['validation', 'labels'], smoke_args=['--profile', 'smoke']),
            dict(id='manager-checks', directory='checks', groups=['validation', 'manager-checks'],
                 interpreter='manager', after=['labels'])],
            test_structure=dict(command=['check_tests.py', '--check'], interpreter='project'))))
        self.registry = Registry(Path(temporary.name) / 'registry')

    # Fixture descriptors

    def bridge_descriptor(self, route=True, **route_changes):
        data = dict(schema=1, adapter_api=1, project_id='org.example.route-bridge', name='Route fixture',
                    interpreter=PYTHON, bridge='bridge.py', results='test-results',
                    adapter_actions=['plan', 'journey_plan', 'settings', 'save_settings'],
                    capabilities=dict(platforms=['host'], operations=['Build', 'Test'], backends={'host': ['Local']}),
                    test_suites=SUITES,
                    journey=dict(schema=1, platforms={'host': dict(operation='Build', backend='Local')},
                                 destinations={'device': dict(label='Device', platforms=['host'])}))
        if route:
            data['test_route'] = {**ROUTE, 'source': SOURCE, 'before': ['Build'], 'journeys': True, **route_changes}
        (self.root / 'bridge.py').write_text(BRIDGE)
        (self.root / 'build-project.json').write_text(json.dumps(data))
        return data

    def command_descriptor(self, route=True, **route_changes):
        data = dict(schema=1, adapter_api=1, project_id='org.example.route-commands', name='Route commands',
                    commands=dict(source=SOURCE, operations={
                        'Build': [dict(id='compile', argv=[sys.executable, '-c', 'pass'], effect='build')],
                        'Package': [dict(id='package', argv=[sys.executable, '-c', 'pass'], effect='build')]}))
        if route:
            interpreters = {'project': '{project}/' + PYTHON, 'manager': '@manager'}
            data['test_route'] = {**ROUTE, 'interpreters': interpreters, 'before': ['Build'], **route_changes}
            data['test_suites'] = SUITES
        (self.root / 'build-project.json').write_text(json.dumps(data))
        return data

    def bridge(self):
        return ProjectBridge(self.registry, self.registry.add(self.root))

    def requests(self):
        path = self.root / 'requests.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    def assert_reports(self, phase):
        junit = [path for path, kind in phase.artifact_types.items() if kind == 'junit']
        timing = [path for path, kind in phase.artifact_types.items() if kind == 'json']
        self.assertEqual(len(junit), 1)
        self.assertEqual(len(timing), 1)
        self.assertEqual(set(phase.artifacts), {*junit, *timing})
        self.assertIn(junit[0], phase.argv)
        self.assertIn(timing[0], phase.argv)
        return junit[0], timing[0]

    # Registration

    def test_registration_validates_bridge_routes(self):
        self.bridge_descriptor()
        descriptor, _ = read_project_descriptor(self.root)
        route = descriptor['test_route']
        self.assertEqual((route['operation'], route['platforms'], route['before'], route['journeys']),
                         ('Test', ['host'], ['Build'], True))
        self.assertEqual(route['inventory']['paths'], 'suite')
        invalid = {
            'runner': dict(runner=['run_tests.py']),
            'report_args': dict(report_args=['--json', '{json}']),
            'interpreters': dict(interpreters={'project': '/usr/bin/python3'}),
            'PATH': dict(interpreters={'project': 'python3/../../bin'}),
            'before': dict(before=['Deploy']),
            'route operation': dict(before=['Test']),
            'platforms': dict(platforms=['ios']),
            'operation': dict(operation='Check'),
            'inventory': dict(inventory={'command': ['x'], 'interpreter': 'missing'}),
            'source': dict(source=['.venv']),
            'environment': dict(environment={'API_TOKEN': 'value'}),
            'unknown': dict(gate=['Build']),
        }
        for name, change in invalid.items():
            with self.subTest(name):
                self.bridge_descriptor(**change)
                with self.assertRaises(ValueError):
                    read_project_descriptor(self.root)
        data = self.bridge_descriptor()
        data['test_route'].pop('source')
        (self.root / 'build-project.json').write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'source'):
            read_project_descriptor(self.root)
        data.pop('journey')
        data['test_route']['source'] = SOURCE
        (self.root / 'build-project.json').write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'journey'):
            read_project_descriptor(self.root)

    def test_registration_validates_command_routes_and_derives_the_operation(self):
        self.command_descriptor()
        descriptor, _ = read_project_descriptor(self.root)
        self.assertEqual(descriptor['capabilities']['operations'], ['Build', 'Package', 'Test'])
        self.assertIsNone(descriptor['test_route']['source'])
        for change in (dict(operation='Build'), dict(before=['Missing']), dict(journeys=True),
                       dict(platforms=['ios'])):
            with self.subTest(change):
                self.command_descriptor(**change)
                with self.assertRaises(ValueError):
                    read_project_descriptor(self.root)
        data = self.command_descriptor()
        data['test_suites'] = [dict(SUITES[0], operations=['Build'])]
        (self.root / 'build-project.json').write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'test_route operation'):
            read_project_descriptor(self.root)

    def test_the_route_operation_can_hold_the_command_cache_slot(self):
        data = self.command_descriptor()
        data['command_caches'] = dict(paths=['tmp/build/Library'], operations=['Test', 'Build'])
        (self.root / 'build-project.json').write_text(json.dumps(data))
        plan = self.bridge().make_plan('Test', 'host', 'Local')
        self.assertEqual(plan.resources, {'project-caches:org.example.route-commands': 1})

    # Test plans

    def test_bridge_test_plan_is_built_by_the_manager_and_runs(self):
        self.bridge_descriptor()
        bridge = self.bridge()
        plan = bridge.make_plan('Test', 'host', 'Local')
        self.assertEqual(self.requests(), [], 'the bridge must not be called for the route operation')
        self.assertEqual([p.id for p in plan.phases], ['test-structure', 'labels.smoke', 'labels', 'manager-checks'])
        structure, smoke, labels, manager = plan.phases
        self.assertEqual((structure.kind, structure.effect, structure.label), ('setup', 'inspect', 'Check test labels'))
        self.assertEqual(structure.argv[0], str(self.root.resolve() / PYTHON))
        self.assertEqual(smoke.dependencies, ('test-structure',))
        self.assertEqual(set(labels.dependencies), {'test-structure', 'labels.smoke'})
        self.assertEqual(set(manager.dependencies), {'test-structure', 'labels.smoke', 'labels'})
        self.assertEqual(manager.argv[0], sys.executable)
        self.assertEqual(manager.environment['PYTHONPATH'], str((Path(__file__).resolve().parents[1] / 'src')))
        self.assertEqual(labels.environment['PYTHONPATH'], '')
        self.assertEqual(labels.environment['ROUTE_FIXTURE'], 'toga_dummy')
        self.assertEqual((smoke.label, labels.label), ('Display-name unit tests (smoke)', 'Display-name unit tests'))
        self.assertEqual(labels.test_files, ('test_labels.py',))
        self.assertEqual(manager.test_files, ('test_manager_import.py',))
        reports = {self.assert_reports(phase) for phase in plan.phases[1:]}
        self.assertEqual(len(reports), 3, 'each phase writes fresh reports')
        self.assertIn('--profile', smoke.argv)
        self.assertEqual(smoke.argv[smoke.argv.index('--suite') + 1], 'labels')
        self.assertEqual(plan.effect, 'test')
        self.assertEqual(plan.adapter['project_id'], 'org.example.route-bridge')
        self.assertEqual(plan.source['test_route']['group'], 'validation')
        snapshot = Path(structure.cwd)
        self.assertTrue((snapshot / 'labels.py').is_file())
        self.assertTrue(Path(plan.workspace).is_relative_to(self.root.resolve() / 'test-results'))
        # The captured source is what runs, not a later working-tree edit.
        (self.root / 'labels.py').write_text("raise RuntimeError('later edit')\n")
        result = Executor().run(plan, self.root / 'test-results' / 'run')
        self.assertEqual(result['status'], 'passed', result)
        junit, timing = self.assert_reports(labels)
        self.assertEqual({case['status'] for case in read_junit(junit)}, {'passed'})
        self.assertEqual(len(read_junit(junit)), 2)
        self.assertEqual(json.loads(Path(timing).read_text())['environment'], 'toga_dummy')
        self.assertEqual(len(read_junit(self.assert_reports(manager)[0])), 1)

    def test_capture_skips_local_caches_beside_test_source(self):
        self.bridge_descriptor()
        cache = self.root / 'tests/__pycache__'
        cache.mkdir()
        (cache / 'test_labels.cpython-312.pyc').write_bytes(b'stale')
        (self.root / 'tests/.DS_Store').write_bytes(b'finder')
        plan = self.bridge().make_plan('Test', 'host', 'Local')
        self.assertNotIn('tests/__pycache__/test_labels.cpython-312.pyc', plan.source['files_sha256'])
        self.assertNotIn('tests/.DS_Store', plan.source['files_sha256'])
        self.assertIn('tests/test_labels.py', plan.source['files_sha256'])
        self.assertFalse((Path(plan.phases[0].cwd) / 'tests/__pycache__').exists())

    def test_one_suite_is_selected_by_its_own_group(self):
        self.bridge_descriptor()
        bridge = self.bridge()
        plan = bridge.make_plan('Test', 'host', 'Local', suite='labels')
        self.assertEqual([p.id for p in plan.phases], ['test-structure', 'labels.smoke', 'labels'])
        self.assertEqual(plan.adapter['test_suite'], 'labels')
        with self.assertRaisesRegex(ValueError, r"'missing' is not declared.*Suites for Test on host: .*labels"):
            bridge.make_plan('Test', 'host', 'Local', suite='missing')
        undeclared = self.bridge()
        undeclared.test_suites = []
        with self.assertRaisesRegex(ValueError, 'declares no test_suites.*build-tests.json'):
            undeclared.make_plan('Test', 'host', 'Local', suite='labels')
        manifest = json.loads((self.root / 'build-tests.json').read_text())
        manifest['suites'][0]['groups'] = ['validation']
        (self.root / 'build-tests.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'own id'):
            bridge.make_plan('Test', 'host', 'Local', suite='labels')
        for values in ({'pattern': 'test_x*'}, {'revision': 'HEAD'}, {'release_tag': 'v1'}):
            with self.subTest(values):
                with self.assertRaisesRegex(ValueError, 'working-tree'):
                    bridge.make_plan('Test', 'host', 'Local', **values)
        saved = bridge.make_plan('Test', 'host', 'Local', suite='manager-checks', revision='working-tree',
                                 pattern='', build_override='', run_overrides={})
        self.assertEqual(saved.phases[-1].id, 'manager-checks')
        self.assertEqual(self.requests(), [])

    def test_failed_labels_check_blocks_suites(self):
        self.bridge_descriptor()
        labels = self.root / 'tests/test_labels.py'
        labels.write_text(labels.read_text().replace("TEST_STAGE = 'smoke'\n", ''))
        plan = self.bridge().make_plan('Test', 'host', 'Local', suite='labels')
        result = Executor().run(plan, self.root / 'test-results' / 'run')
        rows = {row['id']: row['status'] for row in result['phases']}
        self.assertEqual(rows['test-structure'], 'failed')
        self.assertNotEqual(rows.get('labels'), 'passed')

    def test_command_project_test_plan_uses_declared_interpreters(self):
        self.command_descriptor()
        bridge = self.bridge()
        self.assertIn('Test', bridge.operations_for('host'))
        plan = bridge.make_plan('Test', 'host', 'Local')
        self.assertEqual([p.id for p in plan.phases], ['test-structure', 'labels.smoke', 'labels', 'manager-checks'])
        self.assertEqual(plan.phases[0].argv[0], str(self.root.resolve() / PYTHON))
        self.assertTrue(Path(plan.workspace).name.startswith('prepared-'))
        self.assertEqual(set(plan.source['files_sha256']), {
            'labels.py', 'tests/test_labels.py', 'checks/test_manager_import.py', 'build-tests.json',
            'check_tests.py', 'run_tests.py'})
        result = Executor().run(plan, self.root / 'run')
        self.assertEqual(result['status'], 'passed', result)
        single = bridge.make_plan('Test', 'host', 'Local', suite='labels')
        self.assertEqual([p.id for p in single.phases], ['test-structure', 'labels.smoke', 'labels'])

    def test_worker_budget_and_manager_inventory(self):
        manager_source = (Path(__file__).resolve().parents[1] / 'src')
        (self.root / 'manager_inventory.py').write_text(
            'import json, sys\nfrom pathlib import Path\nimport build_manager\n'
            'same = Path(build_manager.__file__).resolve().parents[1] == Path(sys.argv[1]).resolve()\n'
            'print(json.dumps(dict(schema=1, files=[\'tests/test_labels.py\'] if same else [])))\n')
        self.bridge_descriptor(max_workers=2, source=[*SOURCE, 'manager_inventory.py'], inventory={
            'command': ['manager_inventory.py', str(manager_source)], 'interpreter': 'manager'})
        plan = self.bridge().make_plan('Test', 'host', 'Local')
        self.assertEqual(plan.max_workers, 2)
        self.assertEqual({p.id: p.test_files for p in plan.phases}['labels'], ('test_labels.py',),
                         'the inventory ran against the running Manager source')
        self.bridge_descriptor(max_workers=0)
        with self.assertRaisesRegex(ValueError, 'max_workers'):
            read_project_descriptor(self.root)

    def test_failed_command_gates_leave_no_prepared_workspace(self):
        self.command_descriptor()
        bridge = self.bridge()
        (self.root / '.venv').unlink()
        with self.assertRaisesRegex(ValueError, 'missing'):
            bridge.make_plan('Build', 'host', 'Local')
        self.assertEqual(list(bridge.results_directory.glob('prepared-*')), [])

    def test_missing_interpreter_and_frozen_manager_fail_planning(self):
        self.command_descriptor()
        bridge = self.bridge()
        with patch.object(sys, 'frozen', True, create=True):
            with self.assertRaisesRegex(ValueError, 'frozen'):
                bridge.make_plan('Test', 'host', 'Local')
            bridge.make_plan('Test', 'host', 'Local', suite='labels')  # needs only the project interpreter
        (self.root / '.venv').unlink()
        with self.assertRaisesRegex(ValueError, 'missing'):
            bridge.make_plan('Test', 'host', 'Local', suite='labels')

    # Gates

    def test_bridge_build_is_gated_on_the_route_group(self):
        self.bridge_descriptor()
        plan = self.bridge().make_plan('Build', 'host', 'Local')
        gates = ['test-structure', 'labels.smoke', 'labels', 'manager-checks']
        self.assertEqual([p.id for p in plan.phases], [*gates, 'compile', 'package', 'cleanup'])
        phases = {p.id: p for p in plan.phases}
        self.assertEqual(phases['compile'].dependencies, tuple(gates))
        self.assertEqual(phases['package'].dependencies, ('compile',))
        self.assertEqual(phases['cleanup'].dependencies, ())
        self.assertEqual(plan.source, {'adapter': 'build capture'}, 'the adapter source identity is unchanged')
        self.assertNotIn('journey', plan.data())
        self.assertEqual(plan.adapter['test_gates']['source'], 'separate working-tree capture')
        self.assertEqual(len(plan.adapter['test_gates']['files_sha256']), 64)
        self.assertTrue(Path(phases['labels'].cwd).is_relative_to(self.root.resolve() / 'adapter-workspace'))
        request, = self.requests()
        self.assertEqual(request['manager_python'], sys.executable)
        result = Executor().run(plan, self.root / 'test-results' / 'build-run')
        self.assertEqual(result['status'], 'passed', result)

    def test_command_build_tests_the_snapshot_it_builds(self):
        self.command_descriptor()
        bridge = self.bridge()
        plan = bridge.make_plan('Build', 'host', 'Local')
        self.assertEqual([p.id for p in plan.phases][-1], 'compile')
        snapshot = Path(plan.workspace) / 'source'
        self.assertTrue(all(Path(p.cwd) == snapshot for p in plan.phases))
        self.assertEqual(plan.adapter['test_gates']['source'], 'build snapshot')
        self.assertEqual(len(plan.phases[-1].dependencies), 4)
        self.assertEqual([p.id for p in bridge.make_plan('Package', 'host', 'Local').phases], ['package'])
        result = Executor().run(plan, self.root / 'run')
        self.assertEqual(result['status'], 'passed', result)

    def test_deliver_journey_gates_pass_journey_validation(self):
        self.bridge_descriptor()
        plan = self.bridge().make_journey('deliver', ['host'], ['device'])
        phases = {p.id: p for p in plan.phases}
        self.assertEqual(plan.effect, 'deploy')
        self.assertEqual(phases['test-structure'].effect, 'inspect')
        self.assertEqual(len(phases['compile'].dependencies), 4)
        validate_plan(plan)
        self.assertEqual(plan.journey['platforms']['host'], ['labels.smoke', 'labels', 'manager-checks', 'host-check'])
        self.assertIn('test_gates', plan.adapter)
        request, = self.requests()
        self.assertEqual(request['action'], 'journey_plan')
        self.assertEqual(request['manager_python'], sys.executable)
        # Inheriting the delivery effect would make the label check an undeclared delivery.
        inherited = replace(plan, journey={}, phases=tuple(replace(p, effect='inherit') if p.id == 'test-structure'
                                                            else p for p in plan.phases))
        with self.assertRaisesRegex(ValueError, 'delivery'):
            validate_plan(replace(inherited, journey=plan.journey))

    def test_journey_gates_are_opt_in(self):
        self.bridge_descriptor(journeys=False)
        plan = self.bridge().make_journey('deliver', ['host'], ['device'])
        self.assertEqual([p.id for p in plan.phases], ['compile', 'host-check', 'install'])
        self.assertNotIn('test_gates', plan.adapter)

    def test_existing_adapter_test_steps_are_not_duplicated(self):
        self.bridge_descriptor()
        bridge = self.bridge()
        bridge.descriptor['test_route']['before'] = ['Build', 'Test']
        bridge.descriptor['test_route']['operation'] = 'Unused'
        original = Plan.from_data(json.loads(json.dumps(dict(project='Route fixture', operation='Build', source={},
            workspace=str(self.root), phases=[dict(id='labels', argv=[sys.executable, '-c', 'pass'], cwd=str(self.root))]))))
        from build_manager.test_route import with_gates
        with self.assertRaisesRegex(ValueError, 'already has test step'):
            with_gates(bridge, original)
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('test-route-')], [])

    # Unchanged behaviour

    def test_descriptors_without_a_route_are_unchanged(self):
        data = self.bridge_descriptor(route=False)
        descriptor, _ = read_project_descriptor(self.root)
        self.assertEqual(descriptor, data)
        bridge = self.bridge()
        test = bridge.make_plan('Test', 'host', 'Local')
        self.assertEqual([p.id for p in test.phases], ['adapter-tests'])
        build = bridge.make_plan('Build', 'host', 'Local')
        self.assertEqual([p.id for p in build.phases], ['compile', 'package', 'cleanup'])
        self.assertNotIn('test_gates', build.adapter)
        journey = bridge.make_journey('deliver', ['host'], ['device'])
        self.assertEqual([p.id for p in journey.phases], ['compile', 'host-check', 'install'])
        self.assertEqual([r['values'].get('operation') for r in self.requests()], ['Test', 'Build', None])
        command = self.command_descriptor(route=False)
        descriptor, _ = read_project_descriptor(self.root)
        self.assertEqual(descriptor['capabilities']['operations'], ['Build', 'Package'])
        self.assertNotIn('test_route', descriptor)
        command['test_suites'] = SUITES
        (self.root / 'build-project.json').write_text(json.dumps(command))
        with self.assertRaisesRegex(ValueError, 'test_route'):
            read_project_descriptor(self.root)

    def test_manifest_label_check_defaults_to_inspect(self):
        phases = build_test_phases(self.root, 'validation', {'project': sys.executable, 'manager': sys.executable},
                                   ('run_tests.py', '{directory}'))
        self.assertEqual((phases[0].id, phases[0].effect), ('test-structure', 'inspect'))
        self.assertTrue(all(p.effect == 'test' for p in phases[1:]))

    def test_enrolled_command_storage_accepts_route_reports(self):
        # Route reports live beside the build's artifacts, not inside them; retention must
        # still verify completed Test runs and gated builds instead of refusing them.
        data = self.command_descriptor()
        data['commands']['operations']['Build'] = [dict(
            id='compile', effect='build', artifacts=['product.zip'],
            argv=[sys.executable, '-c', "from pathlib import Path; (Path(r'{output}') / 'product.zip').write_bytes(b'p')"])]
        data.update(results='tmp/test-results/build-manager',
                    command_storage=dict(generated={'Build': ['source/build']}, keep_completed=1, max_completed_bytes=0))
        (self.root / 'build-project.json').write_text(json.dumps(data))
        from contextlib import redirect_stdout
        from io import StringIO
        from build_manager.cli import main

        def cli(*argv):
            stream = StringIO()
            with redirect_stdout(stream):
                status = main(['--registry', str(self.registry.directory), *map(str, argv)])
            row = json.loads(stream.getvalue().splitlines()[-1])
            self.assertEqual(status, 0, row)
            return row

        key = cli('add', self.root)['registration']
        for name, operation in (('test', 'Test'), ('build', 'Build')):
            self.registry.save_preset(key, name, dict(goal='advanced', operation=operation, platform='host', backend='Local'))
        for number, preset in enumerate(('test', 'build', 'build')):
            output = self.root / 'tmp/test-results' / f'route-{number}'
            result = cli('start', '--project', key, '--preset', preset, '--output', output)
            maintenance = json.loads((output / 'storage-maintenance.json').read_text())
            self.assertEqual(maintenance['status'], 'passed', maintenance)
            self.assertEqual(result['storage_maintenance'], maintenance)
        # keep_completed=1: the first gated build's payload was compacted by the second.
        self.assertTrue(maintenance['removed'], maintenance)


class SuiteFileTests(unittest.TestCase):
    def test_a_suite_at_the_checkout_root_lists_every_inventoried_file(self):
        from build_manager.test_route import _files_for
        paths = ('tests/test_a.py', 'probes/test_b.py')
        for directory in ('.', './', ''):
            self.assertEqual(_files_for(paths, directory, 'source'), paths)
        self.assertEqual(_files_for(paths, 'tests', 'source'), ('test_a.py',))
        self.assertEqual(_files_for(paths, './tests/', 'checkout'), ('tests/test_a.py',))
        self.assertEqual(_files_for(None, '.', 'source'), ())


if __name__ == '__main__':
    unittest.main()
