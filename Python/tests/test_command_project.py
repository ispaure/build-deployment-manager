# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Real registration/planning/execution without a project bridge or Python environment."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from build_manager import Executor
from build_manager.bridge import ProjectBridge
from build_manager.onboarding import scaffold, probe_adapter, readiness
from build_manager.registry import Registry, read_project_descriptor


class CommandProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project with spaces'
        self.root.mkdir()
        self.registry = Registry(Path(self.temp.name) / 'registry')

    def create(self, code="print('hello')"):
        scaffold(self.root, 'Example', 'org.example.commands', [sys.executable, '-c', code])
        return self.root / 'build-project.json'

    def bridge(self):
        return ProjectBridge(self.registry, self.registry.add(self.root))

    def test_command_project_runs_captured_source_and_retains_artifacts(self):
        path = self.create()
        (self.root / 'input.txt').write_text('before')
        data = json.loads(path.read_text())
        data['commands']['source'] = ['input.txt']
        row = data['commands']['operations']['Check'][0]
        row['argv'] = [sys.executable, '-c', "from pathlib import Path; Path(r'{output}/result.txt').write_text(Path('input.txt').read_text())"]
        row['artifacts'] = ['result.txt']
        path.write_text(json.dumps(data))
        bridge = self.bridge()
        plan = bridge.make_plan('Check', 'host', 'Local')
        (self.root / 'input.txt').write_text('after')
        result = Executor().run(plan, self.root / 'run')
        self.assertEqual(result['status'], 'passed', result)
        self.assertEqual(Path(plan.phases[0].artifacts[0]).read_text(), 'before')
        self.assertEqual(bridge.settings_view(), {})
        self.assertEqual(probe_adapter(self.registry)['stage'], 'adapter_loaded')

    def test_steps_can_name_the_manager_interpreter_and_source(self):
        path = self.create()
        data = json.loads(path.read_text())
        row = data['commands']['operations']['Check'][0]
        row['argv'] = ['{manager_python}', '-B', '-m', 'build_manager.apple_resign', '--help']
        row['environment'] = {'PYTHONPATH': '{manager}'}
        path.write_text(json.dumps(data))
        phase = self.bridge().make_plan('Check', 'host', 'Local').phases[0]
        manager = Path(__file__).resolve().parents[1]
        self.assertEqual(phase.argv[0], sys.executable)
        self.assertEqual(phase.environment['PYTHONPATH'], str(manager))
        self.assertTrue((manager / 'build_manager' / 'apple_resign.py').is_file())

    def test_declared_settings_show_in_project_settings_and_reach_commands(self):
        path = self.create()
        data = json.loads(path.read_text())
        data['settings'] = {
            'firebase.group': 'friends',
            'google_play.package_name': {'value': 'org.example.commands', 'read_only': True},
            'google_play.track': {'value': 'internal', 'choices': ['internal', 'alpha']},
            'auth.google_play_reference': {'value': '/missing/service-account.json', 'kind': 'reference'},
        }
        (self.root / 'input.txt').write_text('x')
        data['commands']['source'] = ['input.txt']
        row = data['commands']['operations']['Check'][0]
        row['argv'] = [sys.executable, '-c', "import os; from pathlib import Path; "
                       "Path(r'{output}/settings.json').write_text(os.environ['BUILD_MANAGER_SETTINGS'])"]
        row['artifacts'] = ['settings.json']
        path.write_text(json.dumps(data))
        bridge = self.bridge()
        profile = self.registry.path.parent / bridge.row['name'] / 'profile.json'
        profile.parent.mkdir(parents=True, exist_ok=True)
        # Values other manager features keep in the same profile survive saves.
        profile.write_text(json.dumps({'schema': 1, 'values': {'devices.android': '["serial"]'}}))

        rows = bridge.settings_view()
        self.assertEqual(rows['firebase.group']['origin'], 'build-project.json default')
        self.assertTrue(rows['google_play.package_name']['read_only'])
        self.assertIn('missing', rows['auth.google_play_reference']['origin'])
        self.assertEqual(rows['config.profile']['value'], str(profile))

        bridge.save_settings({'firebase.group': 'testers', 'google_play.track': 'alpha'})
        rows = bridge.settings_view()
        self.assertEqual((rows['firebase.group']['value'], rows['firebase.group']['origin']),
                         ('testers', 'private project settings'))
        self.assertTrue(rows['firebase.group']['reset']['overridden'])
        with self.assertRaisesRegex(ValueError, 'read-only'):
            bridge.save_settings({'google_play.package_name': 'org.example.other'})
        with self.assertRaisesRegex(ValueError, 'one of'):
            bridge.save_settings({'google_play.track': 'production'})

        plan = bridge.make_plan('Check', 'host', 'Local')
        result = Executor().run(plan, self.root / 'run')
        self.assertEqual(result['status'], 'passed', result)
        self.assertEqual(json.loads(Path(plan.phases[0].artifacts[0]).read_text())['google_play.track'], 'alpha')

        bridge.save_settings({}, resets=['google_play.track'])
        bridge.save_settings({'firebase.group': 'friends'})
        self.assertEqual(json.loads(profile.read_text())['values'], {'devices.android': '["serial"]'})

    def test_invalid_settings_declarations_are_rejected(self):
        path = self.create()
        for settings in ({'Track': 'internal'}, {'google_play.track': 1.5},
                         {'google_play.track': {'value': 'x', 'choices': ['y']}},
                         {'google_play.track': {'value': 'x', 'secret': True}}):
            data = json.loads(path.read_text())
            data['settings'] = settings
            path.write_text(json.dumps(data))
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.registry.add(self.root)

    def test_scaffold_never_overwrites_and_cli_does_not_run_command(self):
        marker = self.root / 'executed'
        args = [sys.executable, '-m', 'build_manager.cli', 'init-project', str(self.root),
                '--name', 'CLI example', '--project-id', 'org.example.cli', '--command',
                sys.executable, '-c', f"open({str(marker)!r}, 'w').close()"]
        first = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertFalse(marker.exists())
        original = (self.root / 'build-project.json').read_bytes()
        self.assertEqual(json.loads(original)['results'], 'tmp/build-manager/runs')
        second = subprocess.run(args, capture_output=True, text=True)
        self.assertNotEqual(second.returncode, 0)
        self.assertEqual((self.root / 'build-project.json').read_bytes(), original)

    def test_command_project_can_declare_timing_json(self):
        path = self.create()
        data = json.loads(path.read_text())
        row = data['commands']['operations']['Check'][0]
        row.update(artifacts=['timing.json'], artifact_types={'timing.json': 'json'})
        path.write_text(json.dumps(data))
        phase = self.bridge().make_plan('Check', 'host', 'Local').phases[0]
        self.assertEqual(phase.artifact_types, {phase.artifacts[0]: 'json'})

    def test_invalid_commands_and_conflicting_capabilities_rejected(self):
        path = self.create()
        original = json.loads(path.read_text())
        for mutate in [lambda d: d['commands']['operations']['Check'][0].update(argv='echo hello'),
                       lambda d: d['commands']['operations']['Check'][0].update(effect='upload'),
                       lambda d: d.update(capabilities={'platforms': ['other']}),
                       lambda d: d['commands'].update(source=['../private']),
                       lambda d: d['commands']['operations']['Check'][0].update(artifacts=['../escape'])]:
            value = json.loads(json.dumps(original)); mutate(value); path.write_text(json.dumps(value))
            with self.assertRaises(ValueError): read_project_descriptor(self.root)

    def test_links_missing_source_and_unsupported_selection_fail(self):
        path = self.create()
        data = json.loads(path.read_text())
        data['commands']['source'] = ['missing.py']; path.write_text(json.dumps(data))
        self.assertFalse(readiness(self.root)['ready'])
        bridge = self.bridge()
        with self.assertRaises(ValueError): bridge.make_plan('Check', 'host', 'Local', pattern='narrow')
        with self.assertRaises(ValueError): bridge.make_plan('Check', 'host', 'Local')
        self.assertFalse((self.root / 'test-results').exists())
        try: (self.root / 'missing.py').symlink_to(Path(self.temp.name) / 'outside')
        except OSError: self.skipTest('Host cannot create symlinks')
        self.assertFalse(readiness(self.root)['ready'])

    def test_check_plans_never_execute_and_missing_executable_is_not_ready(self):
        marker = self.root / 'executed'
        path = self.create(f"open({str(marker)!r}, 'w').close()")
        self.bridge()
        result = probe_adapter(self.registry, prepare_plan_matrix=True)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(len(result['plans']), 1)
        self.assertFalse(marker.exists())
        data = json.loads(path.read_text()); data['commands']['operations']['Check'][0]['argv'] = ['definitely-no-such-command-bdm']
        path.write_text(json.dumps(data))
        self.assertFalse(readiness(self.root)['ready'])

    def test_gui_and_preset_request_options_are_accepted_without_silent_narrowing(self):
        from build_manager.preparation import WorkflowSelection, preparation_request
        self.create()
        bridge = self.bridge()
        selection = WorkflowSelection(goal='validate', operation='Check', platform='host', backend='Local')
        plan = preparation_request(selection).prepare(bridge)
        self.assertEqual(plan.operation, 'Check')
        with self.assertRaises(ValueError):
            bridge.make_plan('Check', 'host', 'Local', build_override='7')

    def test_malformed_step_shapes_fail_as_validation_errors(self):
        path = self.create()
        original = json.loads(path.read_text())
        for field, value in [('argv', []), ('id', []), ('effect', []), ('timeout', 'forever'),
                             ('dependencies', 'step'), ('environment', []), ('environment', {'x': 7}),
                             ('artifacts', 'result.xml'), ('artifact_types', [])]:
            with self.subTest(field=field, value=value):
                data = json.loads(json.dumps(original))
                data['commands']['operations']['Check'][0][field] = value
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError): read_project_descriptor(self.root)
