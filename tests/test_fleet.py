# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""``build-manager fleet``: which projects deliver, with which preset, all started at once.

The registry, git and saved runs are fakes; the runs it starts are stand-ins (or tiny Python
children for the process wrapper), so no project builds, nothing is delivered and no device
is touched.
"""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import time
import unittest
from unittest import mock

from build_manager import fleet

HEAD, OLD = 'b' * 40, 'a' * 40
DELIVERY = dict(goal='deliver', selected_destinations=['ios-devices', 'testflight'], revision='working-tree',
                run_overrides={'devices.ios': '["00008160-001E79182260000A"]'})


class Registry:
    def __init__(self, projects):
        self.projects = projects

    def read(self):
        return dict(projects=self.projects)


class Api:
    def __init__(self, projects):
        self.registry = Registry(projects)

    def presets(self, key):
        return dict(devices={name: [dict(field='devices.ios', platform='ios', id='00008160-001E79182260000A',
                                         name='iPhone Duo')] for name in self.registry.projects[key]['presets']})


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.histories = {}

    def project(self, key, name, presets=None, delivered=OLD, preset='Phones', status='passed', effect='deploy'):
        root = self.root / key
        root.mkdir()
        run = root / 'runs' / 'one'
        run.mkdir(parents=True)
        (run / 'plan.json').write_text(json.dumps(dict(effect='deploy', source=dict(commit=delivered), phases=[
            dict(id='build', effect='build'), dict(id='install', effect=effect)])))
        (run / 'result.json').write_text(json.dumps(dict(status=status, source=dict(commit=delivered), phases=[
            dict(id='build', status='passed'), dict(id='install', status=status)])))
        self.histories[key] = [dict(path=str(run / 'result.json'), status=status, preset=preset, commit=delivered,
                                    started_at='2026-12-30T20:00:00+00:00')] if delivered else []
        return key, dict(name=name, root=str(root), presets=presets if presets is not None else dict(Phones=DELIVERY))

    def git(self, root, *args):
        if args[0] == 'rev-parse':
            return HEAD
        if args[0] == 'status':
            return ''
        if args[0] == 'merge-base':
            return '' if args[2] == OLD else None
        if args[0] == 'rev-list':
            return '3'
        return None

    def plan(self, registered, **options):
        return fleet.plan_fleet(Api(dict(registered)), git=self.git, runs=lambda registry, key: self.histories[key],
                                **options)


class PlanTests(Fixture):
    def test_projects_whose_head_moved_on_deliver_with_their_last_preset(self):
        rows = self.plan([
            self.project('nolf', 'NOLF iOS'),
            self.project('jigsaw', 'Jane Jigsaw', delivered=HEAD),
            self.project('catcade', 'Catcade', delivered=None, presets=dict(Daily=DELIVERY, Checks=dict(goal='validate'))),
            self.project('logistics', 'Logistics')], exclude=['logistics'])
        shown = {row['project']: (row['action'], row['preset'], row['reason']) for row in rows}
        self.assertEqual(shown, {
            'NOLF iOS': ('deliver', 'Phones', '3 commit(s) since its last delivery'),
            'Jane Jigsaw': ('skip', 'Phones', 'already delivered at this commit'),
            'Catcade': ('deliver', 'Daily', 'never delivered')})
        nolf = rows[0]
        self.assertEqual((nolf['head'], nolf['revision'], nolf['destinations']), (HEAD, 'working-tree',
                                                                                  ['ios-devices', 'testflight']))
        self.assertEqual([(row['id'], row['name']) for row in nolf['devices']], [('00008160-001E79182260000A', 'iPhone Duo')])
        self.assertEqual(nolf['last_delivery']['commit'], OLD)

    def test_named_projects_deliver_whatever_their_last_delivery(self):
        rows = self.plan([self.project('jigsaw', 'Jane Jigsaw', delivered=HEAD), self.project('nolf', 'NOLF iOS')],
                         projects=['jane jigsaw'])
        self.assertEqual([(row['project'], row['action']) for row in rows], [('Jane Jigsaw', 'deliver')])
        self.assertIn('named on the command line (already delivered at this commit)', rows[0]['reason'])
        with self.assertRaisesRegex(ValueError, 'No registered project named: missing'):
            self.plan([self.project('other', 'Other')], projects=['missing'])

    def test_a_project_without_a_clear_preset_is_skipped_with_what_to_pass(self):
        two = dict(Daily=DELIVERY, Weekly=DELIVERY)
        rows = self.plan([self.project('a', 'A', presets=two, preset=''),
                          self.project('b', 'B', presets=two, preset=''),
                          self.project('c', 'C', presets=dict(Checks=dict(goal='validate')), preset='')],
                         presets={'B': 'Weekly'})
        shown = {row['project']: (row['action'], row['preset'], row['reason']) for row in rows}
        self.assertEqual(shown['A'][:2], ('skip', ''))
        self.assertIn('choose one of Daily, Weekly with --preset PROJECT=NAME', shown['A'][2])
        self.assertEqual(shown['B'][:2], ('deliver', 'Weekly'))
        self.assertEqual(shown['C'], ('skip', '', 'it has no delivery preset'))
        rows = self.plan([self.project('d', 'D')], presets={'d': 'Nope'})
        self.assertEqual(rows[0]['reason'], 'it has no preset named “Nope”')

    def test_a_run_still_going_or_a_missing_checkout_is_left_alone(self):
        key, entry = self.project('busy', 'Busy')
        self.histories[key].insert(0, dict(path=str(self.root / 'busy' / 'now' / 'result.json'), status='running'))
        gone = dict(name='Gone', root=str(self.root / 'nowhere'), presets=dict(Phones=DELIVERY))
        rows = self.plan([(key, entry), ('gone', gone)])
        self.assertEqual([(row['action'], row['reason'].split(':')[0]) for row in rows],
                         [('skip', 'a run is still going'), ('skip', 'its checkout is missing or is not a git checkout')])

    def test_only_a_delivery_that_passed_counts(self):
        rows = self.plan([self.project('checks', 'Checks', effect='test'),
                          self.project('failed', 'Failed', status='failed')])
        self.assertEqual([(row['action'], row['reason']) for row in rows],
                         [('deliver', 'never delivered'), ('deliver', 'never delivered')])

    def test_a_delivered_commit_off_the_branch_counts_as_moved_on(self):
        rows = self.plan([self.project('moved', 'Moved', delivered='c' * 40)])
        self.assertEqual(rows[0]['action'], 'deliver')
        self.assertIn('which is not in the current branch', rows[0]['reason'])

    def test_each_run_is_the_start_a_person_would_type(self):
        row = dict(project_key='nolf', preset='Phones')
        self.assertEqual(fleet.start_argv(row)[3:], ['start', '--project', 'nolf', '--preset', 'Phones',
                                                     '--device-wait', '0'])
        self.assertEqual(fleet.start_argv(row, registry='/r', confirm=True, authorize_deliveries=True,
                                          device_wait=600)[3:],
                         ['--registry', '/r', 'start', '--project', 'nolf', '--preset', 'Phones', '--device-wait', '600',
                          '--confirm', '--authorize-deliveries'])


class RunTests(unittest.TestCase):
    rows = [dict(project='A', project_key='a', preset='P', action='deliver', root=''),
            dict(project='B', project_key='b', preset='P', action='deliver', root=''),
            dict(project='C', project_key='c', preset='P', action='skip', root='')]

    def test_every_project_starts_at_once(self):
        together = Barrier(2, timeout=5)

        def start(row, argv, cancelled):
            together.wait()  # both are running before either finishes
            return dict(status='passed' if row['project'] == 'A' else 'awaiting_review', output='/runs/' + row['project'],
                        plan_identity='f' * 64), 0
        results = fleet.run_fleet(self.rows, argv_for=lambda row: ['start', row['project_key']], start=start)
        self.assertEqual([(row['project'], row['status'], row['run']) for row in results],
                         [('A', 'passed', '/runs/A'), ('B', 'awaiting_review', '/runs/B')])
        self.assertEqual(fleet.fleet_status(results), 'awaiting_review')

    def test_jobs_bounds_how_many_start_at_once_and_one_failure_stops_none(self):
        running, peak = [0], [0]

        def start(row, argv, cancelled):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            time.sleep(.05)
            running[0] -= 1
            if row['project'] == 'A':
                raise OSError('no such tool')
            return dict(status='failed', error=dict(message='checks failed')), 1
        results = fleet.run_fleet(self.rows, argv_for=lambda row: [], start=start, jobs=1)
        self.assertEqual(peak[0], 1)
        self.assertEqual([(row['status'], row['error']) for row in results],
                         [('failed', 'no such tool'), ('failed', 'checks failed')])
        self.assertEqual(fleet.fleet_status(results), 'failed')

    def test_cancelling_starts_nothing_more(self):
        cancelled = Event()
        cancelled.set()
        results = fleet.run_fleet(self.rows, argv_for=lambda row: [], cancelled=cancelled,
                                  start=lambda *a: self.fail('started'))
        self.assertEqual({row['status'] for row in results}, {'cancelled'})

    def test_the_process_wrapper_returns_the_final_record_and_labels_its_messages(self):
        code = ('import json, sys; print("submodule update", file=sys.stderr); '
                'print(json.dumps({"status": "passed", "output": "/runs/x"}))')
        errors = io.StringIO()
        record, exit_code = fleet.launch(dict(project='NOLF iOS', root=''), [sys.executable, '-c', code], Event(),
                                         errors=errors)
        self.assertEqual((record, exit_code), ({'status': 'passed', 'output': '/runs/x'}, 0))
        self.assertEqual(errors.getvalue(), '[NOLF iOS] submodule update\n')

    def test_cancelling_reaches_a_started_run_as_a_ctrl_c(self):
        code = ('import json, sys, time\ntry:\n    print("ready", file=sys.stderr, flush=True)\n    time.sleep(30)\n'
                'except KeyboardInterrupt:\n    print(json.dumps({"status": "cancelled"}))\n    raise SystemExit(130)\n')
        cancelled = Event()

        class Errors(io.StringIO):
            def write(self, text):
                if 'ready' in text:
                    cancelled.set()  # the run is going: now stop it
                return super().write(text)
        started = time.monotonic()
        record, exit_code = fleet.launch(dict(project='A', root=''), [sys.executable, '-c', code], cancelled,
                                         errors=Errors())
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual((record, exit_code), ({'status': 'cancelled'}, 130))


class CommandTests(unittest.TestCase):
    def call(self, *argv):
        from build_manager.cli import main
        with TemporaryDirectory() as folder, redirect_stdout(io.StringIO()) as output:
            code = main(['--registry', folder, 'fleet', *argv])
        return code, json.loads(output.getvalue().splitlines()[-1])

    def test_dry_run_lists_and_starts_nothing(self):
        rows = [dict(project='A', project_key='a', action='deliver', preset='P')]
        with mock.patch.object(fleet, 'plan_fleet', return_value=rows) as planned, \
                mock.patch.object(fleet, 'run_fleet') as run:
            code, record = self.call('--dry-run', '--exclude', 'Logistics', '--preset', 'A=P', '--project', 'A')
        run.assert_not_called()
        self.assertEqual((code, record['dry_run'], record['projects']), (0, True, rows))
        self.assertEqual(planned.call_args.kwargs, dict(projects=['A'], exclude=['Logistics'], presets={'A': 'P'}))

    def test_a_run_passes_start_its_confirmation_and_exits_by_the_outcome(self):
        rows = [dict(project='A', project_key='a', action='deliver', preset='P')]
        with mock.patch.object(fleet, 'plan_fleet', return_value=rows), \
                mock.patch.object(fleet, 'run_fleet', return_value=[dict(status='awaiting_review')]) as run:
            code, record = self.call('--confirm', '--jobs', '2')
        self.assertEqual((code, record['status']), (3, 'awaiting_review'))
        self.assertEqual(run.call_args.kwargs['jobs'], 2)
        self.assertIn('--confirm', run.call_args.kwargs['argv_for'](dict(project_key='a', preset='P')))
        self.assertNotIn('--authorize-deliveries', run.call_args.kwargs['argv_for'](dict(project_key='a', preset='P')))
        code, record = self.call('--authorize-deliveries')
        self.assertEqual(code, 2)
        code, record = self.call('--preset', 'no-equals-sign', '--dry-run')
        self.assertEqual(code, 2)


if __name__ == '__main__':
    unittest.main()
