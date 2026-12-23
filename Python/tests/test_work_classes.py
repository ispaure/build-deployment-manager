# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Host-wide work-class slots: capacities, queueing, a killed holder freeing its slot, and the slot command."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import scheduler

HOLD = ('import sys;sys.path[:0]={path!r};from build_manager import scheduler;'
        'scheduler.slot({name!r},hold=True,directory={directory!r})')


class WorkClassTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.directory = self.temp / 'resources'
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(scheduler.SLOT_ENVIRONMENT, None)
        os.environ.pop(scheduler.HELD_ENVIRONMENT, None)

    def holder(self, name='compile'):
        """Another process holding one slot of ``name``; closing its stdin releases it."""
        process = subprocess.Popen([sys.executable, '-c', HOLD.format(path=sys.path, name=name,
                                                                      directory=str(self.directory))],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        def release():
            process.kill()
            process.wait()
            process.stdin.close()
            process.stdout.close()
        self.addCleanup(release)
        self.assertEqual(json.loads(process.stdout.readline())['work_class'], name)
        return process

    def test_capacities_default_from_the_core_count_and_saved_ones_override_some(self):
        self.assertEqual(scheduler.default_capacities(8)['compile'], 1)
        self.assertEqual(scheduler.default_capacities(24)['compile'], 2)
        settings = scheduler.configure({'compile': 3}, self.directory)
        self.assertEqual(settings['capacities']['compile'], 3)
        self.assertEqual(settings['capacities']['device'], 1)
        for wrong in ({'compile': 0}, {'gpu': 1}, {'io': 1.5}):
            with self.assertRaisesRegex(ValueError, 'capacities'):
                scheduler.configure(wrong, self.directory)
        with self.assertRaisesRegex(ValueError, 'Unknown work class'):
            scheduler.resource('gpu')

    def test_a_full_class_queues_and_a_killed_holder_frees_its_slot(self):
        scheduler.configure({'compile': 1, 'io': 2}, self.directory)
        marker = self.temp / 'ran'
        run = [sys.executable, '-c', f'import os,pathlib;pathlib.Path({str(marker)!r}).write_text('
                                     f'os.environ[{scheduler.SLOT_ENVIRONMENT!r}])']
        holder = self.holder()
        notes = []
        busy = scheduler.slot('compile', run, wait=0.3, directory=self.directory, message=notes.append)
        self.assertEqual(busy['status'], 'busy')
        self.assertFalse(marker.exists())
        self.assertIn('all 1 are in use', notes[0])
        # Another class, or a class with room, is not held up.
        self.assertEqual(scheduler.slot('io', ['true'], wait=0, directory=self.directory)['status'], 'passed')
        holder.kill()
        holder.wait()
        result = scheduler.slot('compile', ['--', *run], wait=5, directory=self.directory)
        self.assertEqual((result['status'], result['exit_code']), ('passed', 0))
        self.assertEqual(marker.read_text(), 'compile')
        self.assertEqual(scheduler.slot('compile', ['false'], wait=5, directory=self.directory)['exit_code'], 1)

    def test_a_raised_capacity_admits_more_and_a_job_in_a_slot_reuses_it(self):
        scheduler.configure({'compile': 1}, self.directory)
        self.holder()
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'busy')
        scheduler.configure({'compile': 2}, self.directory)
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'passed')
        scheduler.configure({'compile': 1}, self.directory)
        with mock.patch.dict(os.environ, {scheduler.HELD_ENVIRONMENT: 'compile'}):
            self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'],
                             'passed')

    def test_a_nested_request_never_waits_on_a_slot_an_ancestor_holds(self):
        # slot --class metal-check -- build-manager run, whose compile step runs slot --class metal-check.
        scheduler.configure({'metal-check': 1, 'compile': 1}, self.directory)
        self.holder('metal-check')
        report = self.temp / 'inner'
        inner = self.temp / 'inner.py'
        inner.write_text(f'import sys,os\nsys.path[:0]={sys.path!r}\nfrom build_manager import scheduler\n'
                         f'r=scheduler.slot("metal-check",["true"],wait=0,directory={str(self.directory)!r})\n'
                         f'open({str(report)!r},"w").write(r["status"]+" "+os.environ[{scheduler.HELD_ENVIRONMENT!r}])\n')
        with mock.patch.dict(os.environ, {scheduler.HELD_ENVIRONMENT: 'metal-check'}):
            result = scheduler.slot('compile', [sys.executable, str(inner)], wait=5, directory=self.directory)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(report.read_text().split(), ['passed', 'compile,metal-check'])
        # Without the ancestor, the same request queues behind the holder.
        self.assertEqual(scheduler.slot('metal-check', ['true'], wait=0, directory=self.directory)['status'], 'busy')

    def test_the_command_needs_a_command_or_hold_and_exits_75_when_no_slot_freed(self):
        with self.assertRaisesRegex(ValueError, 'Name the command'):
            scheduler.slot('io', [], directory=self.directory)
        with self.assertRaisesRegex(ValueError, 'not both'):
            scheduler.slot('io', ['true'], hold=True, directory=self.directory)
        from build_manager.cli import main
        scheduler.configure({'device': 1}, self.directory)
        self.holder('device')
        stream, errors = StringIO(), StringIO()
        original = scheduler.HostResourceSlots.__init__

        def here(slots, directory=None):
            original(slots, self.directory)
        from contextlib import redirect_stderr
        with redirect_stdout(stream), redirect_stderr(errors), \
                mock.patch.object(scheduler.HostResourceSlots, '__init__', here):
            code = main(['--registry', str(self.temp / 'registry'), 'slot', '--class', 'device',
                         '--wait', '0', '--', 'true'])
        self.assertEqual(code, 75)
        self.assertEqual(stream.getvalue(), '')
        self.assertEqual(json.loads(errors.getvalue().splitlines()[-1])['status'], 'busy')
        # stdout carries only the command's output, so slot -- cmd | parser works.
        ran = subprocess.run([sys.executable, '-m', 'build_manager.cli', '--registry', str(self.temp / 'registry'),
                              'slot', '--class', 'io', '--', sys.executable, '-c', 'print(42)'],
                             capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
        self.assertEqual((ran.returncode, ran.stdout), (0, '42\n'), ran.stderr)
        self.assertEqual(json.loads(ran.stderr.splitlines()[-1])['exit_code'], 0)


    def test_a_step_class_is_its_own_or_one_its_command_implies(self):
        from build_manager import Phase
        cases = {('xcodebuild', '-scheme', 'App'): 'compile', ('/usr/bin/xcrun', 'simctl', 'boot', 'x'): 'simulator',
                 ('xcrun', 'devicectl', 'device', 'install'): 'device', ('cmake', '--build', 'build'): 'compile',
                 ('cmake', '-S', '.'): '', ('adb', 'install', 'a.apk'): 'device', ('adb', 'logcat'): '',
                 ('swift', 'build'): 'compile', ('python3', 'tool.py'): '', ('ninja',): 'compile'}
        for argv, expected in cases.items():
            self.assertEqual(scheduler.inferred_class(argv), expected, argv)
        phase = Phase('build', ('xcodebuild',), '/tmp')
        self.assertEqual(scheduler.phase_class(phase), 'compile')
        from dataclasses import replace
        self.assertEqual(scheduler.phase_class(replace(phase, work_class='none')), '')
        self.assertEqual(scheduler.phase_class(replace(phase, work_class='metal-check')), 'metal-check')
        with self.assertRaisesRegex(ValueError, 'work class'):
            replace(phase, work_class='gpu')

    def test_project_patterns_class_unclassed_steps_and_plans_omit_an_empty_class(self):
        from build_manager import Phase, Plan
        plan = Plan('Fixture', 'Build', {}, (Phase('check-host-walk', ('python3', 'walk.py'), '/tmp'),
                                             Phase('build-host', ('python3', 'b.py'), '/tmp', work_class='io'),
                                             Phase('verify', ('python3', 'v.py'), '/tmp')), '/tmp/w')
        self.assertNotIn('work_class', plan.data()['phases'][0])
        classed = scheduler.classify(plan, {'check-host-*': 'metal-check', 'build-*': 'compile'})
        self.assertEqual([phase.work_class for phase in classed.phases], ['metal-check', 'io', ''])
        self.assertEqual(Plan.from_data(classed.data()).phases[0].work_class, 'metal-check')
        with self.assertRaisesRegex(ValueError, 'work_classes'):
            scheduler.validate_patterns({'x': 'gpu'})

    def test_a_run_step_queues_for_its_class_with_slot_jobs_and_names_it_to_its_command(self):
        from threading import Thread
        import time
        from build_manager import Executor, Phase, Plan
        from build_manager.resources import HostResourceSlots
        scheduler.configure({'compile': 1}, self.directory)
        marker = self.temp / 'class'
        phase = Phase('build', (sys.executable, '-c', f'import os,pathlib;pathlib.Path({str(marker)!r})'
                                                      f'.write_text(os.environ[{scheduler.SLOT_ENVIRONMENT!r}])'),
                      str(self.temp), effect='build', work_class='compile')
        plan = Plan('Fixture', 'Build', {}, (phase,), str(self.temp / 'workspace'))
        holder = self.holder()
        reports = []
        original = HostResourceSlots.__init__

        def here(slots, directory=None):
            original(slots, self.directory)
        with mock.patch.object(HostResourceSlots, '__init__', here):
            worker = Thread(target=lambda: reports.append(Executor().run(plan, self.temp / 'run')))
            worker.start()
            time.sleep(1)
            self.assertFalse(marker.exists())
            holder.kill()
            worker.join(30)
        self.assertEqual(reports[0]['status'], 'passed', reports)
        self.assertEqual(marker.read_text(), 'compile')
        # slot --class compile -- build-manager run: the run's compile step reuses that slot.
        marker.unlink()
        self.holder()
        with mock.patch.object(HostResourceSlots, '__init__', here), \
                mock.patch.dict(os.environ, {scheduler.HELD_ENVIRONMENT: 'compile'}):
            report = Executor().run(plan, self.temp / 'nested')
        self.assertEqual(report['status'], 'passed', report)
        self.assertEqual(marker.read_text(), 'compile')


if __name__ == '__main__':
    unittest.main()
