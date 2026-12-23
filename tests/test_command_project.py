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
        # The run stores step-numbered copies; the index maps each declared name to its copy.
        artifact = result['phases'][0]['artifacts'][0]
        self.assertEqual(artifact['name'], 'result.txt')
        index = json.loads((self.root / 'run/artifacts/index.json').read_text())
        stored = Path(artifact['path']).name
        self.assertEqual(index['by_name'], {'result.txt': stored})
        self.assertEqual(index['artifacts'][0]['step'], plan.phases[0].id)
        self.assertEqual((self.root / 'run/artifacts' / stored).read_text(), 'before')
        self.assertEqual(bridge.settings_view(), {})
        self.assertEqual(probe_adapter(self.registry)['stage'], 'adapter_loaded')

    def test_operations_name_the_commit_their_source_was_captured_from(self):
        path = self.create()
        (self.root / 'input.txt').write_text('tracked')
        data = json.loads(path.read_text())
        data['commands']['source'] = ['input.txt']
        row = data['commands']['operations']['Check'][0]
        row['argv'] = [sys.executable, '-c', "import json, os; from pathlib import Path; "
                       "Path(r'{output}/revision.json').write_text(json.dumps({k: v for k, v in os.environ.items() "
                       "if k.startswith('BUILD_MANAGER_SOURCE_')}))"]
        row['artifacts'] = ['revision.json']
        path.write_text(json.dumps(data))
        git = lambda *args: subprocess.run(['git', '-C', str(self.root), *args], check=True,
                                           capture_output=True, text=True).stdout.strip()
        git('init', '-q')
        git('add', '.')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'first')
        git('tag', 'v1.0')
        commit = git('rev-parse', 'HEAD')
        bridge = self.bridge()
        clean = bridge.make_plan('Check', 'host', 'Local')
        self.assertEqual((clean.source['commit'], clean.source['dirty'], clean.source['describe']),
                         (commit, False, 'v1.0'))
        (self.root / 'input.txt').write_text('edited')
        edited = bridge.make_plan('Check', 'host', 'Local')
        # A build started later, after the checkout moved on, still names its capture.
        (self.root / 'input.txt').write_text('tracked')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'second', '--allow-empty')
        for plan, describe, dirty in ((clean, 'v1.0', '0'), (edited, 'v1.0-dirty', '1')):
            result = Executor().run(plan, self.root / ('run-' + describe))
            self.assertEqual(result['status'], 'passed', result)
            self.assertEqual(json.loads(Path(plan.phases[0].artifacts[0]).read_text()), {
                'BUILD_MANAGER_SOURCE_COMMIT': commit, 'BUILD_MANAGER_SOURCE_DIRTY': dirty,
                'BUILD_MANAGER_SOURCE_DESCRIBE': describe})

    def test_steps_can_name_the_manager_interpreter_and_source(self):
        path = self.create()
        data = json.loads(path.read_text())
        row = data['commands']['operations']['Check'][0]
        row['argv'] = ['{manager_python}', '-B', '-m', 'build_manager.apple_resign', '--help']
        row['environment'] = {'PYTHONPATH': '{manager}'}
        path.write_text(json.dumps(data))
        phase = self.bridge().make_plan('Check', 'host', 'Local').phases[0]
        manager = (Path(__file__).resolve().parents[1] / 'src')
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

    def test_check_project_prepares_each_operation_and_leaves_no_capture(self):
        path = self.create()
        (self.root / 'manager').mkdir()
        (self.root / 'manager/tool.py').write_text('print("ok")\n')
        (self.root / 'helper.py').write_text('NAME = 1\n')
        (self.root / 'docs').mkdir()
        (self.root / 'docs/guide.md').write_text('# Guide\n')
        (self.root / '.gitignore').write_text('/tmp/\n/local/\n')
        data = json.loads(path.read_text())
        data['commands']['source'] = ['manager']
        data['commands']['operations']['Check'][0]['argv'] = [sys.executable, 'manager/tool.py']
        data['commands']['operations']['Build'] = [dict(id='build', effect='build', argv=[sys.executable, 'manager/tool.py'])]
        path.write_text(json.dumps(data))
        for argv in (['init', '-q'], ['add', '.'], ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                                   'commit', '-qm', 'fixture']):
            subprocess.run(['git', *argv], cwd=self.root, check=True, capture_output=True)
        bridge = self.bridge()
        result = probe_adapter(self.registry)
        self.assertEqual(sorted(row['operation'] for row in result['plans']), ['Build', 'Check'])
        self.assertTrue(all(row['status'] == 'prepared' for row in result['plans']))
        # The captures were only checked: none is left behind.
        self.assertEqual(list(bridge.results_directory.glob('prepared-*')), [])
        self.assertEqual(list(bridge.results_directory.glob('.prepared-*')), [])
        self.assertEqual(result['status'], 'passed_with_warnings')
        self.assertEqual(result['source_coverage']['uncovered'], ['docs/guide.md', 'helper.py'])
        data['commands']['excluded'] = ['docs', 'helper.*']
        path.write_text(json.dumps(data))
        self.assertEqual(probe_adapter(self.registry)['status'], 'passed')
        # Files steps read from {project}, and an upstream codebase kept as it is, need no exclusion.
        data['commands'].pop('excluded')
        data['commands']['project_inputs'] = ['docs']
        data['layout'] = {'upstream': ['helper.py']}
        path.write_text(json.dumps(data))
        self.assertEqual(probe_adapter(self.registry)['status'], 'passed')
        skipped = probe_adapter(self.registry, prepare_plan_matrix=False)
        self.assertEqual((skipped['status'], skipped['plans']), ('not_checked', []))
        self.assertIn('build procedure is not checked', skipped['message'])
        from build_manager.cli import main
        from contextlib import redirect_stdout
        from io import StringIO
        for argv, code in ((['--no-prepare'], 0), (['--no-prepare', '--strict'], 1), (['--strict'], 0)):
            with redirect_stdout(StringIO()):
                self.assertEqual(main(['--registry', str(self.registry.directory), 'check-project', *argv]), code, argv)

    def test_capture_skips_git_ignored_files_unless_asked_and_refuses_generated_scratch(self):
        path = self.create()
        (self.root / 'android/app/src').mkdir(parents=True)
        (self.root / 'android/app/src/Main.java').write_text('class Main {}')
        for name in ('android/app/build/outputs/app.apk', 'android/app/.cxx/cache.bin', 'android/local.log'):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(b'stale build')
        (self.root / '.gitignore').write_text('build/\n.cxx/\n*.log\n')
        data = json.loads(path.read_text())
        data['commands']['source'] = ['android']
        data['commands']['operations']['iOS'] = [dict(id='ios', effect='build', argv=[sys.executable, '-c', 'pass'],
                                                      artifacts=['app.zip'])]
        data['commands']['operations']['Android'] = [dict(id='apk', effect='build', argv=[sys.executable, '-c', 'pass'],
                                                          artifacts=['app.apk'])]
        data['command_storage'] = dict(generated={'Android': ['source/android/app/build', 'source/android/app/.cxx']})
        path.write_text(json.dumps(data))
        for argv in (['init', '-q'], ['add', '.'], ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                                   'commit', '-qm', 'fixture']):
            subprocess.run(['git', *argv], cwd=self.root, check=True, capture_output=True)
        bridge = self.bridge()
        plan = bridge.make_plan('iOS', 'host', 'Local')
        self.assertEqual(sorted(plan.source['files_sha256']), ['android/app/src/Main.java'])
        report = probe_adapter(self.registry, prepare_plan_matrix=False)
        self.assertEqual({row['path'] for row in report['ignored_under_source']['paths']},
                         {'android/app/build', 'android/app/.cxx', 'android/local.log'})
        self.assertFalse(report['ignored_under_source']['captured'])
        # Opting in copies ignored files; another operation's generated scratch then refuses the capture.
        data['commands']['include_ignored'] = True
        path.write_text(json.dumps(data))
        bridge = self.bridge()
        with self.assertRaisesRegex(ValueError, 'source/android/app/.cxx, source/android/app/build'):
            bridge.make_plan('iOS', 'host', 'Local')
        data['command_storage'] = dict(generated={'Android': ['source/.git/x']})
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'reaches into .git'):
            read_project_descriptor(self.root)

    def test_an_optional_operation_missing_its_executable_leaves_the_project_ready(self):
        path = self.create()
        data = json.loads(path.read_text())
        check = data['commands']['operations']['Check'][0]
        gone = str(self.root / 'tmp/runtime/bin/python')
        data['commands']['operations'].update({
            name: [dict(check, id=name.lower().replace(' ', '-'), argv=[gone, '-c', 'pass'])]
            for name in ('Research One', 'Research Two')})
        path.write_text(json.dumps(data))
        ready = readiness(self.root)
        self.assertEqual((ready['stage'], ready['ready']), ('partially_configured', True))
        self.assertEqual(ready['missing'], [gone])
        self.assertEqual(ready['message'].count(gone), 1)
        self.assertEqual(ready['unavailable'], ['Research One', 'Research Two'])
        self.assertEqual(ready['operations']['Check'], dict(ready=True, missing=[]))
        self.bridge()
        result = probe_adapter(self.registry)
        self.assertEqual((result['status'], result['unavailable']), ('passed', ['Research One', 'Research Two']))
        # Every operation unavailable, or one the journey builds with, is not ready.
        check['argv'] = [gone]
        path.write_text(json.dumps(data))
        self.assertEqual((readiness(self.root)['stage'], readiness(self.root)['ready']), ('prerequisites_missing', False))
        check['argv'] = [sys.executable, '-c', 'pass']
        data['journey'] = dict(destinations=dict(phone=dict(provider='ios-device', build='Research One', artifact='a.zip')))
        ready = readiness(self.root, data)
        self.assertFalse(ready['ready'])
        self.assertIn('The journey needs Research One', ready['message'])

    def test_the_operation_picker_flags_operations_that_cannot_run(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QComboBox
        from build_manager.configuration_ui import mark_unavailable_operations
        QApplication.instance() or QApplication([])
        path = self.create()
        data = json.loads(path.read_text())
        data['commands']['operations']['Research'] = [dict(data['commands']['operations']['Check'][0], id='research',
                                                           argv=['definitely-no-such-command-bdm'])]
        path.write_text(json.dumps(data))
        bridge = self.bridge()
        combo = QComboBox()
        combo.addItems(['Check', 'Research'])
        mark_unavailable_operations(combo, bridge)
        self.assertIsNone(combo.itemData(0, Qt.ItemDataRole.ToolTipRole))
        self.assertIn('missing definitely-no-such-command-bdm', combo.itemData(1, Qt.ItemDataRole.ToolTipRole))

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
