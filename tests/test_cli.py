# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Portable automation contracts using isolated adapters and real harmless children."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from build_manager import Phase, Plan
from build_manager.api import ManagerAPI, read_logs, run_plan
from build_manager.cli import main
from build_manager.retention import remove_tree


class CLITests(unittest.TestCase):
    def test_zero_platform_journey_reaches_project_policy_instead_of_parser_rejection(self):
        from build_manager.cli import parser_for_cli
        args = parser_for_cli().parse_args(['journey', '--goal', 'deliver',
            '--destination', 'devices', '--output', 'plan.json'])
        self.assertEqual(args.platforms, [])
        self.assertEqual(args.destinations, ['devices'])

    def setUp(self):
        self.temp = TemporaryDirectory(prefix='manager CLI café ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        # Windows can briefly retain the exited venv launcher image. Use the
        # same bounded removal policy as manager-owned build workspaces.
        self.addCleanup(remove_tree, self.root)
        self.registry = self.root / 'private'

    def invoke(self, *args, code=0):
        stream = StringIO()
        with redirect_stdout(stream):
            actual = main(['--registry', str(self.registry), *map(str, args)])
        rows = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(actual, code, rows)
        self.assertEqual(rows[-1]['cli_schema'], 1)
        return rows[-1]

    def test_failures_log_readably_to_stderr_without_touching_json_or_opening_windows(self):
        from contextlib import redirect_stderr
        from unittest.mock import patch
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(['--registry', str(self.registry), 'list', '--unknown-option'])
        self.assertEqual(code, 2)
        record = json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual(record['error']['code'], 'invalid_arguments')
        # Not a terminal: plain text, no colour escapes, no traceback by default.
        self.assertIn('[ERR] build-manager | request: unrecognized arguments', err.getvalue())
        self.assertNotIn('\033[', err.getvalue())
        self.assertNotIn('Traceback', err.getvalue())
        out, err = StringIO(), StringIO()
        with patch('build_manager.cli.execute', side_effect=TypeError('unexpected shape')), \
                redirect_stdout(out), redirect_stderr(err):
            code = main(['--registry', str(self.registry), 'list'])
        self.assertEqual(code, 1)
        record = json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual(record['error'], dict(code='internal_error', message='TypeError: unexpected shape'))
        self.assertIn('[CRT] build-manager | list: TypeError: unexpected shape', err.getvalue())
        self.assertIn('Traceback', err.getvalue())

    def plan(self, *phases, effect='test'):
        plan = Plan('Fixture', 'Check', {'revision': 'literal source'}, tuple(phases),
                    str(self.root / 'workspace'), effect=effect)
        path = self.root / 'prepared plan.json'
        plan.save(path)
        return plan, path

    def phase(self, name, code, **values):
        return Phase(name, (sys.executable, '-c', code), str(self.root), **values)

    def fixture_project(self, **descriptor_fields):
        root = self.root / 'project'
        root.mkdir()
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(root / '.venv')], check=True)
        interpreter = '.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python'
        descriptor = dict(schema=1, adapter_api=1, project_id='fixture.cli', name='Fixture',
            interpreter=interpreter, bridge='bridge.py', capabilities=dict(
                platforms=['native'], operations=['Check'], backends={'native': ['Local']}),
            run_fields=[dict(id='notes', label='Notes')], **descriptor_fields)
        (root / 'build-project.json').write_text(json.dumps(descriptor))
        (root / 'bridge.py').write_text('''import json, sys
from pathlib import Path
request = json.load(sys.stdin)
Path('adapter-called').touch()
assert 'build_manager' not in sys.modules
if request['action'] == 'plan':
    result = dict(project='Fixture', operation='Check', source=request['values'],
        workspace=str(Path.cwd() / 'workspace'), phases=[dict(id='check',
        argv=[sys.executable, '-c', "print('project child')"], cwd=str(Path.cwd()))])
    if 'results_directory' in request:
        result['source']['fixture_results_directory'] = request['results_directory']
elif request['action'] == 'storage_inventory':
    result = [dict(group='Fixtures', name='old', path=str(Path.cwd() / 'generated/old'), protected='')]
elif request['action'] == 'storage_maintenance':
    assert 'results_directory' not in request
    result = dict(status='passed', owner=str(Path.cwd()))
elif request['action'] == 'run_storage_maintenance':
    run = request['values']['run']
    assert Path(request['manager_checkout']).is_absolute()
    assert Path(request['manager_python']).is_file()
    assert Path(request['results_directory']).is_absolute()
    saved = json.loads((Path(run['output']) / 'result.json').read_text())
    assert saved['plan_identity'] == run['plan_identity']
    assert run['workspace'] == str(Path.cwd() / 'workspace')
    result = dict(status='passed', output=run['output'])
elif request['action'] == 'delete_storage':
    assert request['values']['selections'] == {'Fixtures': ['old']}
    result = dict(removed=['old'], skipped=[])
elif request['action'] == 'set_app_version':
    value = request['values']['version']
    if value != '0.1.16': raise ValueError('Fixture version is unsupported')
    Path('version.txt').write_text(value)
    result = dict(version=value)
elif request['action'] == 'settings':
    result = {'notes': {'value': 'project default'}}
elif request['action'] == 'retained_delivery_plan':
    result = dict(saved_run=request.get('saved_run'))
else:
    raise RuntimeError('unexpected adapter action')
print(json.dumps(dict(schema=1, result=result)))
''')
        key = self.invoke('add', root)['registration']
        return root, key

    def save_check_preset(self, key):
        source = self.root / 'check-preset.json'
        source.write_text(json.dumps(dict(goal='advanced', operation='Check', platform='native', backend='Local')))
        self.invoke('save-preset', 'check', '--project', key, '--file', source)

    def test_project_declared_presets_are_ignored(self):
        _, key = self.fixture_project(presets={'check': dict(operation='Check', platform='native', backend='Local')})
        self.assertEqual(self.invoke('presets', '--project', key), dict(
            self.invoke('presets', '--project', key), saved={}))
        self.assertNotIn('suggested', self.invoke('presets', '--project', key))
        self.invoke('start', '--project', key, '--preset', 'check', code=1)

    def test_run_storage_maintenance_gets_exact_run_context(self):
        _, key = self.fixture_project(adapter_actions=['plan', 'run_storage_maintenance'])
        self.save_check_preset(key)
        result = self.invoke('start', '--project', key, '--preset', 'check')
        self.assertEqual(result['storage_maintenance'], dict(status='passed', output=result['output']))

    def test_registered_layout_preserves_old_plan_maintenance_history_and_original_log(self):
        root, key = self.fixture_project(adapter_actions=['plan', 'storage_maintenance'])
        self.save_check_preset(key)
        descriptor = (root / 'build-project.json').read_bytes()
        origin = self.invoke('list')['projects'][key]['descriptor']
        old = Path(self.invoke('start', '--project', key, '--preset', 'check')['output'])
        self.assertEqual(old.parent, root.resolve() / 'test-results/build-manager')
        old_plan = (old / 'plan.json').read_bytes()
        old_log = self.invoke('logs', old, '--step', 'check')
        self.invoke('set-results-layout', key, 'tmp')
        resumed = self.invoke('resume', old)
        self.assertEqual(resumed['storage_maintenance'], dict(status='passed', owner=str(root.resolve())))
        self.assertEqual((old / 'plan.json').read_bytes(), old_plan)
        legacy_files = {p: p.stat().st_mtime_ns for p in old.parent.rglob('*') if p.is_file()}
        new = Path(self.invoke('start', '--project', key, '--preset', 'check')['output'])
        self.assertEqual(new.parent, root.resolve() / 'tmp/build-manager/runs')
        self.assertTrue((root / 'tmp/build-manager/README.md').is_file())
        self.assertRegex(new.name, r'^\d{8}-\d{6}-[a-z0-9-]+-[0-9a-f]{8}$')
        self.assertEqual({p: p.stat().st_mtime_ns for p in old.parent.rglob('*') if p.is_file()}, legacy_files)
        new_plan = json.loads((new / 'plan.json').read_bytes())
        self.assertEqual(new_plan['adapter'], json.loads(old_plan)['adapter'])
        self.assertNotIn('fixture_results_directory', json.loads(old_plan)['source'])
        self.assertEqual(new_plan['source']['fixture_results_directory'], str(new.parent))
        self.assertEqual((root / 'build-project.json').read_bytes(), descriptor)
        self.assertEqual(self.invoke('list')['projects'][key]['descriptor'], origin)
        for layout, directory in [('tmp', new.parent), ('descriptor', old.parent)]:
            self.invoke('set-results-layout', key, layout)
            history = self.invoke('history', '--project', key)
            self.assertEqual(history['directory'], str(directory))
            self.assertEqual({row['path'] for row in history['runs']}, {str(p / 'result.json') for p in (old, new)})
        self.assertEqual(self.invoke('logs', old, '--step', 'check'), old_log)
        self.assertEqual(old_log['log'], str(old / 'check.log'))
        self.assertEqual(self.invoke('logs', new, '--step', 'check')['text'], old_log['text'])

    def test_version_edit_uses_trusted_project_bridge_and_propagates_rejection(self):
        root, key = self.fixture_project()
        result = self.invoke('set-version', '0.1.16', '--project', key)
        self.assertEqual(result['version'], '0.1.16')
        self.assertEqual((root / 'version.txt').read_text(), '0.1.16')
        self.invoke('set-version', 'unsupported', '--project', key, code=1)
        self.assertEqual((root / 'version.txt').read_text(), '0.1.16')

    def test_inspect_resolves_registration_name_identity_path_and_key_without_execution(self):
        root, key = self.fixture_project()
        for selector in (key, 'Fixture', 'fixture.cli', str(root)):
            with self.subTest(selector=selector):
                result = self.invoke('inspect', selector)
                self.assertEqual(result['registration']['root'], str(root.resolve()))
        self.assertFalse((root / 'adapter-called').exists())
        second = self.root / 'worktree'
        second.mkdir()
        (second / 'build-project.json').write_bytes((root / 'build-project.json').read_bytes())
        self.invoke('add', second, '--name', 'Fixture worktree')
        failure = self.invoke('inspect', 'fixture.cli', code=1)
        self.assertIn('matches 2 registrations', failure['error']['message'])
        self.assertEqual(self.invoke('inspect', 'Fixture worktree')['registration']['root'], str(second.resolve()))
        # --project works like the other commands; one project, given once.
        self.assertEqual(self.invoke('inspect', '--project', 'Fixture worktree')['registration']['root'],
                         str(second.resolve()))
        self.assertIn('needs one project', self.invoke('inspect', code=2)['error']['message'])
        self.assertIn('once', self.invoke('inspect', 'Fixture', '--project', 'Fixture worktree', code=2)['error']['message'])

    def test_discover_prepare_execute_and_read_project_history(self):
        root, key = self.fixture_project()
        choices = self.invoke('capabilities', '--project', key)
        self.assertEqual(choices['targets']['native']['Check'], ['Local'])
        self.assertFalse((root / 'adapter-called').exists())
        inputs = self.invoke('inputs', '--project', key)
        self.assertEqual(inputs['defaults']['notes'], 'project default')
        (root / 'adapter-called').unlink()
        path = self.root / 'plan.json'
        prepared = self.invoke('plan', '--project', key, '--operation', 'Check', '--target', 'native',
            '--backend', 'Local', '--run-value', 'notes=literal ; $(nothing) = café', '--output', path)
        self.assertTrue((root / 'adapter-called').exists())
        shown = self.invoke('show-plan', path)
        self.assertEqual(shown['identity'], prepared['identity'])
        self.assertEqual(shown['plan']['source']['run_overrides']['notes'], 'literal ; $(nothing) = café')
        self.assertFalse((root / 'workspace').exists())
        output = root / 'test-results/build-manager/example'
        result = self.invoke('run', path, '--output', output, '--expect-identity', prepared['identity'])
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(self.invoke('logs', output, '--step', 'check')['text'], 'project child')
        self.assertEqual(self.invoke('status', output)['counts'], {'passed': 1})
        self.assertEqual(self.invoke('history', '--project', key)['runs'][0]['status'], 'passed')
        # Like history, status can name a project: its latest run.
        self.assertEqual(self.invoke('status', '--project', key), self.invoke('status', output))
        self.invoke('status', output, '--project', key, code=2)

    def test_run_without_output_writes_a_fresh_run_into_project_results(self):
        root, key = self.fixture_project()
        path = self.root / 'plan.json'
        prepared = self.invoke('plan', '--project', key, '--operation', 'Check', '--target', 'native',
            '--backend', 'Local', '--output', path)
        result = self.invoke('run', path, '--project', key, '--expect-identity', prepared['identity'])
        self.assertEqual(result['status'], 'passed')
        history = self.invoke('history', '--project', key)['runs']
        self.assertEqual(len(history), 1)
        run = Path(history[0]['path']).parent
        self.assertEqual(run.parent.resolve(), Path(self.invoke('history', '--project', key)['directory']).resolve())
        self.assertIn('-check-', run.name)

    def test_run_without_output_refuses_a_plan_for_another_checkout(self):
        _, key = self.fixture_project()
        plan, path = self.plan(self.phase('check', 'print("ok")'))
        failure = self.invoke('run', path, '--project', key, code=1)
        self.assertIn('not for the selected project', failure['error']['message'])

    def test_failure_summary_events_and_bounded_logs(self):
        plan, path = self.plan(self.phase('broken', 'print("x" * 20000); print("compiler failure"); raise SystemExit(7)'),
                              self.phase('blocked', 'raise AssertionError()', dependencies=('broken',)))
        output = self.root / 'failure'
        with patch.dict(os.environ, {'TEST_API_KEY': 'synthetic-private-token'}):
            result = self.invoke('run', path, '--output', output, '--events', code=1)
        self.assertEqual(result['phases'][0]['exit_code'], 7)
        self.assertIn('compiler failure', result['phases'][0]['summary'])
        self.assertEqual(result['phases'][1]['status'], 'skipped')
        tail = self.invoke('logs', output, '--step', 'broken', '--max-bytes', '80', '--tail-lines', '1')
        self.assertTrue(tail['truncated'])
        self.assertEqual(tail['text'], 'compiler failure')
        self.assertLessEqual(tail['bytes_read'], 80)
        self.assertEqual(self.invoke('status', output, '--full')['schema'], 1)

    def test_child_arguments_are_literal_and_timeouts_remain_supervised(self):
        argument = 'spaces café ; $(nothing) = literal'
        phase = Phase('arguments', (sys.executable, '-c', 'import sys; print(sys.argv[1])', argument), str(self.root))
        plan, path = self.plan(phase, self.phase('timeout', 'import time; time.sleep(30)', timeout=.2))
        output = self.root / 'arguments'
        result = self.invoke('run', path, '--output', output, code=1)
        self.assertEqual(result['phases'][1]['status'], 'timeout')
        self.assertEqual(self.invoke('logs', output, '--step', 'arguments')['text'], argument)

    def test_invalid_requests_are_json_and_do_not_launch(self):
        marker = self.root / 'launched'
        plan, path = self.plan(self.phase('check', f'from pathlib import Path; Path({str(marker)!r}).touch()'))
        output = self.root / 'output'
        self.invoke('run', path, '--output', output, '--expect-identity', 'wrong', code=1)
        self.assertFalse(marker.exists())
        self.assertFalse(output.exists())
        # Without --output, a run needs the plan's registration to place it in project results.
        self.assertIn('Pass --output', self.invoke('run', path, code=1)['error']['message'])
        self.assertFalse(marker.exists())
        for values in (['bad'], ['notes=a', 'notes=b']):
            arguments = [item for value in values for item in ('--run-value', value)]
            self.invoke('plan', '--operation', 'Check', '--target', 'native', '--backend', 'Local',
                        *arguments, '--output', path, code=1)
        self.assertFalse(marker.exists())

    def test_delivery_review_identity_resume_and_no_duplicate_effect(self):
        artifact = self.root / 'candidate'
        delivered = self.root / 'delivered'
        plan, path = self.plan(
            self.phase('prepare', f'from pathlib import Path; Path({str(artifact)!r}).write_text("candidate")',
                       artifacts=(str(artifact),)),
            self.phase('deliver', f'from pathlib import Path; p=Path({str(delivered)!r}); assert not p.exists(); p.touch()',
                       dependencies=('prepare',), effect='upload'))
        output = self.root / 'delivery'
        self.invoke('run', path, '--output', output, code=3)
        self.assertFalse(delivered.exists())
        review = self.invoke('review', output)
        digest = review['approvals'][0]['identity']
        self.invoke('resume', output, '--approval-identity', 'deliver=' + digest, code=1)
        self.invoke('resume', output, '--confirm', '--approval-identity', 'deliver=wrong', code=1)
        self.assertFalse(delivered.exists())
        result = self.invoke('resume', output, '--confirm', '--approval-identity', 'deliver=' + digest)
        self.assertEqual(result['status'], 'passed')
        self.assertTrue(delivered.exists())
        self.invoke('resume', output)
        self.assertEqual(self.invoke('review', output)['approvals'], [])

    def test_ready_delivery_can_continue_without_retrying_failed_checks(self):
        failed_marker = self.root / 'failed-count'
        delivered = self.root / 'independent-delivery'
        artifact = self.root / 'ready-artifact'
        plan, path = self.plan(
            self.phase('failed-check', f'from pathlib import Path; p=Path({str(failed_marker)!r}); p.write_text(p.read_text()+"x" if p.exists() else "x"); raise SystemExit(1)'),
            self.phase('blocked', 'raise AssertionError("blocked delivery must remain blocked")', dependencies=('failed-check',), effect='upload'),
            self.phase('prepare', f'from pathlib import Path; Path({str(artifact)!r}).write_text("verified bytes")', artifacts=(str(artifact),)),
            self.phase('deliver', f'from pathlib import Path; p=Path({str(delivered)!r}); assert not p.exists(); p.touch()', dependencies=('prepare',), effect='upload'))
        output = self.root / 'partial-delivery'
        self.invoke('run', path, '--output', output, code=3)
        original = json.loads((output / 'result.json').read_text())
        retained = {row['id']: row for row in original['phases'] if row['id'] in {'failed-check', 'blocked'}}
        digest = self.invoke('review', output)['approvals'][0]['identity']
        self.invoke('resume', output, '--no-retry-failed', '--confirm', '--approval-identity', 'deliver=wrong', code=1)
        self.assertFalse(delivered.exists())
        guidance = self.invoke('status', output)['continuation']
        self.assertEqual(guidance['pending_actions'], ['deliver'])
        command = next(row['argv'] for row in guidance['next_actions'] if row['id'] == 'continue-ready')
        self.assertIn('--no-retry-failed', command)
        self.assertIn('--approve-step', command)
        result = self.invoke(*command[1:], code=1)
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(delivered.exists())
        self.assertEqual(failed_marker.read_text(), 'x')
        report = json.loads((output / 'result.json').read_text())
        self.assertEqual({row['id']: row for row in report['phases'] if row['id'] in retained}, retained)
        self.assertFalse(report['attempts'][-1]['retry_failed'])
        self.invoke('resume', output, '--no-retry-failed', code=1)
        self.assertEqual(failed_marker.read_text(), 'x')
        self.assertEqual(self.invoke('review', output)['approvals'], [])

    def test_confirmed_start_policy_runs_github_while_testflight_waits(self):
        from dataclasses import replace
        published = self.root / 'published'
        wait_for_publication = f'''
from pathlib import Path
import time

published = Path({str(published)!r})
deadline = time.monotonic() + 8
while not published.exists() and time.monotonic() < deadline:
    time.sleep(.05)
assert published.exists()
'''
        base, path = self.plan(
            self.phase('validate', 'pass'),
            self.phase('testflight', wait_for_publication, dependencies=('validate',),
                       effect='upload', provider='testflight'),
            self.phase('github', f'from pathlib import Path; Path({str(published)!r}).touch()',
                       dependencies=('validate',), effect='publish', provider='github'),
        )
        base = replace(base, max_workers=2)
        with patch.object(ManagerAPI, 'prepare_preset', return_value=base):
            prepared = self.invoke('plan', '--preset', 'Fixture', '--authorize-deliveries', '--output', path)
            self.assertTrue(all(not phase.approval_required for phase in Plan.load(path).phases[1:]))
            output = self.root / 'authorize-at-start'
            self.invoke('run', path, '--output', output, code=1)
            self.invoke('start', '--preset', 'Fixture', '--authorize-deliveries', '--output', output, code=1)
            self.assertFalse(published.exists())
            self.assertEqual(self.invoke('run', path, '--output', output, '--confirm',
                                          '--expect-identity', prepared['identity'])['status'], 'passed')
            published.unlink()
            self.assertEqual(self.invoke('start', '--preset', 'Fixture', '--authorize-deliveries', '--confirm',
                                          '--output', self.root / 'confirmed-start')['status'], 'passed')
        self.assertTrue(published.exists())

    def test_named_pending_approval_verifies_inputs_and_rejects_ambiguous_scope(self):
        artifact, delivered = self.root / 'candidate', self.root / 'delivered'
        plan, path = self.plan(
            self.phase('prepare', f'from pathlib import Path; Path({str(artifact)!r}).write_text("candidate")',
                       artifacts=(str(artifact),)),
            self.phase('deliver', f'from pathlib import Path; Path({str(delivered)!r}).touch()',
                       dependencies=('prepare',), effect='upload'))
        output = self.root / 'named-approval'
        self.invoke('run', path, '--output', output, code=3)
        for arguments in [('--approve-step', 'deliver'),
                ('--confirm', '--approve-step', 'missing'),
                ('--confirm', '--approve-step', 'prepare'),
                ('--confirm', '--approve-step', 'deliver', '--approve-step', 'deliver'),
                ('--confirm', '--approve-step', 'deliver', '--approval-identity', 'deliver=wrong')]:
            self.invoke('resume', output, *arguments, code=1)
            self.assertFalse(delivered.exists())
        artifact.write_text('tampered')
        self.invoke('resume', output, '--confirm', '--approve-step', 'deliver', code=1)
        self.assertFalse(delivered.exists())
        artifact.write_text('candidate')
        self.assertEqual(self.invoke('resume', output, '--confirm', '--approve-step', 'deliver')['status'], 'passed')
        self.invoke('resume', output, '--confirm', '--approve-step', 'deliver', code=1)

    def test_changed_artifact_and_unknown_effect_cannot_be_retried(self):
        artifact = self.root / 'candidate'
        plan, path = self.plan(
            self.phase('prepare', f'from pathlib import Path; Path({str(artifact)!r}).write_text("candidate")',
                       artifacts=(str(artifact),)),
            self.phase('deliver', 'raise SystemExit(9)', dependencies=('prepare',), effect='upload'))
        output = self.root / 'delivery'
        self.invoke('run', path, '--output', output, code=3)
        digest = self.invoke('review', output)['approvals'][0]['identity']
        artifact.write_text('changed')
        self.invoke('review', output, code=1)
        self.invoke('resume', output, '--confirm', '--approval-identity', 'deliver=' + digest, code=1)
        artifact.write_text('candidate')
        self.assertEqual(self.invoke('resume', output, '--confirm', '--approval-identity', 'deliver=' + digest,
                                     code=1)['status'], 'unknown')
        before = self.invoke('status', output, '--full')
        result = self.invoke('resume', output, '--confirm', code=1)
        self.assertEqual(result['status'], 'unknown')
        after = self.invoke('status', output, '--full')
        self.assertEqual(after['phases'], before['phases'])
        self.assertEqual(self.invoke('review', output)['unresolved_steps'], ['deliver'])
        self.invoke('resume', output, '--confirm', '--approve-step', 'deliver', code=1)
        self.assertEqual(self.invoke('status', output, '--full')['phases'], after['phases'])

    def test_external_plan_needs_confirmation_before_creating_output(self):
        plan, path = self.plan(self.phase('external', 'pass'), effect='dispatch')
        output = self.root / 'external'
        self.invoke('run', path, '--output', output, code=1)
        self.assertFalse(output.exists())

    def test_saved_presets_share_gui_registry_and_start_by_project_name(self):
        root, key = self.fixture_project()
        choices = dict(operation='Check', platform='native', backend='Local', revision='working-tree',
                       run_overrides={'notes':'saved notes'}, goal='advanced')
        source = self.root / 'choices.json'; source.write_text(json.dumps(choices))
        self.invoke('save-preset', 'Everyday', '--project', 'Fixture', '--file', source)
        self.assertEqual(self.invoke('presets', '--project', 'fixture.cli')['saved']['Everyday'], choices)
        self.invoke('save-preset', 'Everyday', '--project', key, '--file', source, code=1)
        self.invoke('save-preset', 'Everyday', '--project', key, '--file', source, '--replace')
        path = self.root / 'preset.json'
        self.invoke('plan', '--project', 'Fixture', '--preset', 'Everyday', '--output', path)
        self.assertEqual(Plan.load(path).source['run_overrides'], {'notes':'saved notes'})
        output = self.root / 'preset-run'
        self.assertEqual(self.invoke('start', '--project', 'Fixture', '--preset', 'Everyday',
                                    '--output', output)['status'], 'passed')
        self.invoke('start', '--project', key, '--preset', 'Everyday', '--output', output, code=1)
        self.invoke('plan', '--project', key, '--preset', 'missing', '--output', path, code=1)
        self.invoke('plan', '--project', key, '--preset', 'Everyday', '--backend', 'Local', '--output', path, code=1)
        self.invoke('plan', '--project', key, '--preset', 'Everyday', '--exclude-destination', 'devices', '--output', path, code=1)

    def test_presets_name_the_devices_they_deliver_to(self):
        root, key = self.fixture_project()
        api = ManagerAPI(self.registry)
        catalog = self.registry / 'configuration' / 'devices'
        catalog.mkdir(parents=True, exist_ok=True)
        (catalog / 'ios.ini').write_text('[devices]\n00008160-001E79182260000A = iPhone Duo\n', encoding='utf-8')
        (catalog / 'android.ini').write_text('[devices]\nf5f78ef1 = NoteAir5C\n', encoding='utf-8')
        choices = dict(operation='Check', platform='native', backend='Local',
                       run_overrides={'notes': '["00008160-001E79182260000A", "f5f78ef1", "GONE-1"]'})
        api.save_preset('Phones', choices, project=key)
        api.save_preset('Plain', dict(choices, run_overrides={'notes': 'tester notes'}), project=key)
        listed = self.invoke('presets', '--project', key)
        self.assertEqual(listed['saved']['Phones'], choices)  # unchanged; names are added beside it
        self.assertEqual([(row['id'], row['name']) for row in listed['devices']['Phones']],
                         [('00008160-001E79182260000A', 'iPhone Duo'), ('f5f78ef1', 'NoteAir5C'), ('GONE-1', None)])
        self.assertEqual(listed['devices']['Plain'], [])
        from build_manager.device_catalog import device_names, named_devices
        self.assertEqual(named_devices('["f5f78ef1", "GONE-1"]', device_names(self.registry)),
                         'NoteAir5C (f5f78ef1), GONE-1')
        self.assertIsNone(named_devices('["GONE-1"]', device_names(self.registry)))
        self.assertIsNone(named_devices('tester notes', device_names(self.registry)))
        (catalog / 'tvos.ini').write_text('not a catalog', encoding='utf-8')
        self.assertEqual(len(device_names(self.registry)), 2)  # an unreadable catalog adds none

    def test_retained_delivery_tells_the_adapter_whether_the_saved_runs_build_passed(self):
        from build_manager.bridge import ProjectBridge
        from build_manager.registry import Registry
        from build_manager.retained_delivery import saved_run
        root, key = self.fixture_project()
        run = self.root / 'saved'
        run.mkdir()
        (run / 'plan.json').write_text(json.dumps(dict(effect='deploy', phases=[
            dict(id='build', effect='build'), dict(id='tests', effect='test'), dict(id='install')])))
        (run / 'result.json').write_text(json.dumps(dict(status='failed', outcome='install_pending', plan_identity='i',
            phases=[dict(id='build', status='passed'), dict(id='tests', status='passed'),
                    dict(id='install', status='failed')])))
        facts = dict(status='failed', outcome='install_pending', build_passed=True, failed_steps=['install'],
                     plan_identity='i')
        self.assertEqual(saved_run(run), facts)
        answer = ProjectBridge(Registry(self.registry), key).call(
            'retained_delivery_plan', run_directory=str(run), destinations=[], run_overrides={})
        self.assertEqual(answer['saved_run'], facts)
        report = json.loads((run / 'result.json').read_text())
        report['phases'][1]['status'] = 'failed'
        (run / 'result.json').write_text(json.dumps(report))
        self.assertFalse(saved_run(run)['build_passed'])
        self.assertIsNone(saved_run(self.root / 'nowhere'))

    def test_preset_run_inputs_are_validated_ephemeral_and_shared_with_start(self):
        root, key = self.fixture_project()
        api = ManagerAPI(self.registry)
        choices = dict(operation='Check', platform='native', backend='Local',
                       run_overrides={'notes': 'saved'})
        api.save_preset('Release', choices, project=key)
        path = self.root / 'override-plan.json'
        self.invoke('plan', '--project', key, '--preset', 'Release',
                    '--run-value', 'notes=current tester notes', '--output', path)
        self.assertEqual(Plan.load(path).source['run_overrides'], {'notes': 'current tester notes'})
        self.assertEqual(api.presets(key)['saved']['Release'], choices)
        self.invoke('plan', '--project', key, '--preset', 'Release',
                    '--run-value', 'undeclared=value', '--output', self.root / 'bad.json', code=1)
        output = self.root / 'override-run'
        self.assertEqual(self.invoke('start', '--project', key, '--preset', 'Release',
                                    '--run-value', 'notes=run only', '--output', output)['status'], 'passed')
        self.assertEqual(Plan.load(output / 'plan.json').source['run_overrides'], {'notes': 'run only'})
        self.assertEqual(api.presets(key)['saved']['Release'], choices)

    def test_storage_requires_reviewed_selection_and_confirmation(self):
        root, key = self.fixture_project()
        entries = self.invoke('storage', '--project', key)['entries']
        self.assertEqual(entries[0]['name'], 'old')
        (root / 'adapter-called').unlink()
        self.invoke('storage', '--project', key, '--delete', 'Fixtures=old', code=1)
        self.assertFalse((root / 'adapter-called').exists())
        self.invoke('storage', '--project', key, '--delete', 'invalid', '--confirm', code=2)
        self.assertFalse((root / 'adapter-called').exists())
        outcome = self.invoke('storage', '--project', key, '--delete', 'Fixtures=old', '--confirm')
        self.assertEqual(outcome['removed'], ['old'])
        self.assertTrue((root / 'adapter-called').exists())

    def test_journey_presets_use_selected_platforms_hosts_and_inputs(self):
        root, key = self.fixture_project()
        api = ManagerAPI(self.registry)
        choices = dict(goal='deliver', selected_platforms=['native'], selected_destinations=['devices'],
                       platform_backends={'native':'Local'}, run_overrides={'notes':'exact saved value'},
                       revision='HEAD', platform='obsolete-hidden-value', operation='obsolete-hidden-value')
        api.save_preset('Delivery', choices, project=key)
        plan, _ = self.plan(self.phase('check', 'print("ok")'))
        with patch('build_manager.bridge.ProjectBridge.__init__', return_value=None), \
                patch('build_manager.bridge.ProjectBridge.make_journey', return_value=plan) as make:
            from build_manager.bridge import ProjectBridge
            bridge = ProjectBridge(None)
            bridge.key=key; bridge.row={'presets':{'Delivery':choices}}
            bridge.platforms=('native',); bridge.journey_capability={'platforms':{'native':{'backend':'Local'}}}
            bridge.run_fields=[dict(id='notes', label='Notes', workflow_option=True),
                               dict(id='recipients', label='Recipients', destinations=['devices'])]
            with patch.object(api, '_project', return_value=bridge):
                self.assertEqual(api.prepare_preset('Delivery').identity, plan.identity)
                api.prepare_preset('Delivery', exclude_destinations=['devices'])
                # Excluding every destination keeps the platform checks as validation only.
                self.assertEqual(make.call_args.args, ('validate', ['native'], []))
                self.assertEqual(choices['selected_destinations'], ['devices'])
                bridge.row['presets']['Recipients'] = dict(choices, run_overrides={
                    'notes': 'kept', 'recipients': '["device-id"]'})
                api.prepare_preset('Recipients', exclude_destinations=['devices'])
                self.assertEqual(make.call_args.kwargs['run_overrides'], {'notes': 'kept'})
                bridge.row['presets']['Devices only'] = dict(choices, selected_platforms=[])
                with self.assertRaisesRegex(ValueError, 'no platform validation'):
                    api.prepare_preset('Devices only', exclude_destinations=['devices'])
                with self.assertRaisesRegex(ValueError, 'selected by this preset'):
                    api.prepare_preset('Delivery', exclude_destinations=['unknown'])
                api.prepare_preset('Delivery')
        self.assertEqual(make.call_args.args, ('deliver', ['native'], ['devices']))
        self.assertEqual(make.call_args.kwargs['backends'], {'native':'Local'})
        self.assertEqual(make.call_args.kwargs['revision'], 'HEAD')
        self.assertEqual(make.call_args.kwargs['run_overrides'], {'notes':'exact saved value'})

    def test_engine_change_needs_bound_review_and_preserves_passed_gate_provenance(self):
        from build_manager.identity import capture_engine_source_identity, engine_review_identity
        from build_manager.api import review_run
        marker = self.root / 'once'
        plan, path = self.plan(self.phase('gate', 'print("validated")'),
            self.phase('retry', f'from pathlib import Path; p=Path({str(marker)!r}); exists=p.exists(); p.touch(); raise SystemExit(0 if exists else 7)',
                       dependencies=('gate',)))
        output = self.root / 'engine-change'
        first = run_plan(path, output)
        current = capture_engine_source_identity()
        current['manager'] = dict(current['manager'], fingerprint='changed-engine')
        with patch('build_manager.identity.capture_engine_source_identity', return_value=current):
            with self.assertRaisesRegex(ValueError, 'identity changed'):
                run_plan(path, output, resume=True)
            with self.assertRaisesRegex(ValueError, 'identity changed'):
                run_plan(path, output, resume=True, engine_review='stale')
            review = review_run(output)['engine_change']
            self.assertEqual(review['identity'], engine_review_identity(first['engine'], current))
            result = run_plan(path, output, resume=True, engine_review=review['identity'])
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['engine_history'][0]['previous'], first['engine'])
        self.assertEqual(result['engine_history'][0]['retained_phases'], ['gate'])
        self.assertEqual(result['phases'][0]['started_at'], first['phases'][0]['started_at'])

    def test_running_log_is_readable_before_phase_completion(self):
        plan, path = self.plan(self.phase('check', 'print("live checkpoint", flush=True)'))
        output = self.root / 'active'
        observed = []
        def event(value):
            if value.get('type') == 'output':
                observed.append(read_logs(output, 'check')['text'])
        report = run_plan(path, output, event=event)
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(observed, ['live checkpoint'])

    def test_log_paths_and_sizes_are_validated(self):
        plan, path = self.plan(self.phase('check', 'print("hello")'))
        output = self.root / 'output'
        self.invoke('run', path, '--output', output)
        for step in ('../private', 'missing'):
            self.invoke('logs', output, '--step', step, code=1)
        for args in (('--max-bytes', '65537'), ('--tail-lines', '0')):
            self.invoke('logs', output, '--step', 'check', *args, code=1)
        report_path = output / 'result.json'
        report = json.loads(report_path.read_text())
        report['phases'][0]['log'] = '../outside.log'
        report_path.write_text(json.dumps(report))
        self.invoke('logs', output, '--step', 'check', code=1)
        if os.name != 'nt':
            report['phases'][0]['log'] = 'check.log'
            report_path.write_text(json.dumps(report))
            (output / 'check.log').unlink()
            (output / 'check.log').symlink_to(path)
            with self.assertRaisesRegex(ValueError, 'run directory'):
                read_logs(output, 'check')

    def test_large_records_scan_environment_once_and_keep_pem_state_per_string(self):
        from build_manager.cli import redact
        from build_manager.redaction import Redactor
        payload = {'cases': [{'name': 'case ' + str(i)} for i in range(2000)],
                   'pem': '-----BEGIN PRIVATE KEY-----\nprivate bytes\n-----END PRIVATE KEY-----\n',
                   'after': 'independent field'}
        with patch('build_manager.cli.Redactor', wraps=Redactor) as factory:
            result = redact(payload)
        self.assertEqual(factory.call_count, 1)
        self.assertNotIn('private bytes', result['pem'])
        self.assertEqual(result['after'], payload['after'])
        self.assertEqual(result['cases'], payload['cases'])

    def test_errors_and_logs_redact_inherited_credentials(self):
        token = 'synthetic-private-token-12345'
        with patch.dict(os.environ, {'TEST_API_KEY': token}):
            plan, path = self.plan(self.phase('secret', 'import os; print(os.environ["TEST_API_KEY"]); raise SystemExit(1)'))
            output = self.root / 'secret'
            self.assertNotIn(token, json.dumps(self.invoke('run', path, '--output', output, code=1)))
            self.assertNotIn(token, self.invoke('logs', output, '--step', 'secret')['text'])
            self.assertNotIn(token, json.dumps(self.invoke('show-plan', self.root / token, code=1)))

    def test_python_api_and_real_module_entrypoints_are_headless(self):
        plan, path = self.plan(self.phase('hello', 'print("hello")'))
        result = run_plan(plan, self.root / 'api', expected_identity=plan.identity)
        self.assertEqual(result['status'], 'passed')
        self.assertIsInstance(ManagerAPI(self.registry).registry.read(), dict)
        for module, args in (('build_manager.cli', ['show-plan', str(path)]),
                             ('build_manager', [str(path), '--output', str(self.root / 'legacy')])):
            process = subprocess.run([sys.executable, '-m', module, *args], text=True, capture_output=True, timeout=30)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertTrue(all(isinstance(json.loads(line), dict) for line in process.stdout.splitlines()))
        process = subprocess.run([sys.executable, '-c',
            'import sys; from build_manager.api import ManagerAPI; import build_manager.cli; '
            'assert not any(k.startswith(("PySide6", "PyQt", "Logistics")) for k in sys.modules)'],
            text=True, capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_editable_console_resolves_pinned_dependency_from_foreign_cwd(self):
        environment = dict(os.environ)
        environment.pop('PYTHONPATH', None)
        environment.pop('PYTHONHOME', None)
        decoy = self.root / 'commonUtils'
        decoy.mkdir()
        (decoy / '__init__.py').write_text('raise AssertionError("foreign dependency must not load")')
        console = Path(sysconfig.get_path('scripts')) / ('build-manager.exe' if os.name == 'nt' else 'build-manager')
        self.assertTrue(console.is_file(), 'Run with the installed manager interpreter')
        process = subprocess.run([str(console), '--registry', str(self.registry), 'list'],
            cwd=self.root, env=environment, text=True, capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout)['projects'], {})
        code = ('from pathlib import Path; import build_manager, commonUtils; '
                'assert Path(commonUtils.__file__).resolve() == '
                'Path(build_manager.__file__).resolve().parents[2] / "vendor/commonUtils/__init__.py"')
        process = subprocess.run([sys.executable, '-c', code], cwd=self.root, env=environment,
                                 text=True, capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 0, process.stderr)

    @unittest.skipIf(os.name == 'nt', 'POSIX signal; native Windows cancellation needs acceptance')
    def test_sigterm_cancels_owned_child_and_retains_outcome(self):
        plan, path = self.plan(self.phase('wait', 'import time; print("ready", flush=True); time.sleep(30)'))
        output = self.root / 'cancel'
        process = subprocess.Popen([sys.executable, '-m', 'build_manager.cli', '--registry', str(self.registry), 'run', str(path),
            '--output', str(output), '--events'], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            # Readiness comes from the owned child, not a scheduling delay.
            from concurrent.futures import ThreadPoolExecutor
            def ready():
                for line in process.stdout:
                    value = json.loads(line)
                    if value.get('event', {}).get('type') == 'output':
                        return
                raise AssertionError('Child exited before readiness')
            with ThreadPoolExecutor() as pool:
                future = pool.submit(ready)
                try:
                    future.result(timeout=15)
                except Exception:
                    process.kill()
                    raise
            process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 130, stderr)
            self.assertEqual(json.loads(stdout.splitlines()[-1])['status'], 'cancelled')
            self.assertEqual(self.invoke('status', output)['status'], 'cancelled')
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
