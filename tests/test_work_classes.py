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

HOST_STATE = scheduler.host_state
# The holder sees the same steady host as the tests, whatever this machine's load is.
HOLD = ('import sys;sys.path[:0]={path!r};from build_manager import scheduler;'
        'scheduler.host_state=lambda *a,**k:dict(mode="normal",load_per_core=0.5,pressure=1);'
        'scheduler.slot({name!r},hold=True,directory={directory!r})')


class WorkClassTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.directory = self.temp / 'resources'
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(scheduler.SLOT_ENVIRONMENT, None)
        os.environ.pop(scheduler.HELD_ENVIRONMENT, None)
        # A steady host, so capacities are the configured ones; admission has its own tests.
        self.state = dict(mode='normal', load_per_core=0.5, pressure=1)
        self.enterContext(mock.patch.object(scheduler, 'host_state', lambda *args, **kwargs: self.state))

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

    def test_the_queue_overview_names_each_held_slots_project_and_the_hosts_state(self):
        scheduler.configure({'io': 2}, self.directory)
        self.holder('io')
        shown = scheduler.overview(self.directory, devices=False)
        self.assertEqual(shown['host']['mode'], 'normal')
        io = next(row for row in shown['classes'] if row['name'] == 'io')
        self.assertEqual((io['capacity'], io['allowed_now'], io['running'], io['waiting']),
                         (2, 2, [dict(slot=0, project='ad-hoc')], []))
        self.assertNotIn('simulators', shown)

    def test_a_project_limit_holds_its_jobs_below_the_machines_capacity(self):
        scheduler.configure({'compile': 2}, self.directory)
        self.holder()  # An ad-hoc job holds one of two compile slots.
        os.environ['BUILD_MANAGER_WORK_LIMITS'] = json.dumps({'compile': 1})
        notes = []
        capped = scheduler.slot('compile', ['true'], wait=0, directory=self.directory, message=notes.append)
        self.assertEqual(capped['status'], 'busy')
        self.assertIn('ad-hoc allows 1 at once', notes[0])
        # Another project, or the same one without its limit, still gets the free slot.
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory,
                                        project='other')['status'], 'passed')
        del os.environ['BUILD_MANAGER_WORK_LIMITS']
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'passed')
        from build_manager.work_queue import validate_limits
        with self.assertRaisesRegex(ValueError, 'whole numbers 1–64'):
            validate_limits({'compile': 0})

    def test_capacities_default_from_the_core_count_and_saved_ones_override_some(self):
        self.assertEqual(scheduler.default_capacities(8)['compile'], 1)
        self.assertEqual(scheduler.default_capacities(24)['compile'], 2)
        self.assertEqual([scheduler.default_capacities(cores)['metal-check'] for cores in (2, 8, 12, 16, 32)],
                         [2, 2, 3, 4, 4])
        settings = scheduler.configure({'compile': 3}, self.directory)
        self.assertEqual(settings['capacities']['compile'], 3)
        self.assertEqual(settings['capacities']['device'], 2)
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
        self.assertIn('1 running, 1 allowed now', notes[0])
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

    def test_a_busy_host_admits_one_heavy_job_and_a_quiet_one_admits_an_extra(self):
        scheduler.configure({'compile': 2, 'io': 1}, self.directory)
        self.holder()
        self.state = dict(mode='busy', load_per_core=2.0, pressure=1)
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'busy')
        # io is not a heavy class, so load does not limit it.
        self.assertEqual(scheduler.slot('io', ['true'], wait=0, directory=self.directory)['status'], 'passed')
        self.state = dict(mode='normal', load_per_core=1.0, pressure=1)
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'passed')
        self.holder()
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'busy')
        self.state = dict(mode='quiet', load_per_core=0.1, pressure=1)
        self.assertEqual(scheduler.slot('compile', ['true'], wait=0, directory=self.directory)['status'], 'passed')

    def test_busy_starts_and_ends_at_different_loads_and_memory_pressure_counts(self):
        self.enterContext(mock.patch.object(scheduler, 'host_state', HOST_STATE))
        self.enterContext(mock.patch('build_manager.host_load.cores', return_value=10))
        now = [1000.0]

        def state(load, pressure=1):
            now[0] += 10
            return scheduler.host_state(self.directory, load=lambda: load, pressure=lambda: pressure,
                                        clock=lambda: now[0])['mode']
        self.assertEqual(state(9.0), 'normal')
        self.assertEqual(state(13.0), 'busy')
        self.assertEqual(state(9.0), 'busy')  # Above calm (7.5): still busy.
        self.assertEqual(state(7.0), 'normal')
        self.assertEqual(state(3.0), 'quiet')
        self.assertEqual(state(3.0, pressure=2), 'busy')
        # Samples are shared for a few seconds rather than taken on every admission probe.
        first = scheduler.host_state(self.directory, load=lambda: 50.0, pressure=lambda: 1, clock=lambda: now[0])
        self.assertEqual(first['mode'], 'busy')
        with self.assertRaisesRegex(ValueError, 'quiet <= calm < busy'):
            scheduler.configure(directory=self.directory, admission={'calm_load_per_core': 2.0})
        settings = scheduler.configure(directory=self.directory, admission={'quiet_extra': 0})
        self.assertEqual(settings['admission']['busy_load_per_core'], 1.25)
        self.assertEqual(scheduler.requirement('compile', self.directory)[1], {'class:compile': 2})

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


    def test_the_managers_step_id_defaults(self):
        cases = {'build-host': 'compile', 'build-device': 'compile', 'build-simulator': 'compile',
                 'ios-build': 'compile', 'compile-shaders': 'compile', 'upload-testflight': 'io',
                 'firebase-distribute': 'io', 'sign-duo-development': 'io', 'package-ipa': 'io',
                 'verify-symbols-simulator': 'io', 'verify-retail': 'io', 'boot-simulator': 'simulator',
                 'run-sim-smoke': 'simulator', 'ui-tests': 'simulator', 'install-ios-device-3': 'device',
                 'ready-ipad': 'device', 'probe-device': 'device', 'test': 'test', 'test-unit': 'test',
                 'host-tests': 'test', 'validate-assets': 'test', 'release-validation': 'test', 'lint': 'test',
                 'test-device': 'device', 'check-host-services': '', 'link-services-host': ''}
        for step, expected in cases.items():
            self.assertEqual(scheduler.default_class(step), expected, step)
        from build_manager import Phase, Plan
        plan = Plan('Fixture', 'Build', {}, (Phase('test-unit', ('xcodebuild', 'test'), '/tmp'),
                                             Phase('check', ('python3', 'c.py'), '/tmp')), '/tmp/w')
        self.assertEqual([(row['work_class'], row['source']) for row in scheduler.explain(plan)],
                         [('compile', 'command'), ('none', 'none')])

    def test_a_step_class_is_its_own_or_one_its_command_implies(self):
        from build_manager import Phase
        cases = {('xcodebuild', '-scheme', 'App'): 'compile', ('/usr/bin/xcrun', 'simctl', 'boot', 'x'): 'simulator',
                 ('xcrun', 'devicectl', 'device', 'install'): 'device', ('cmake', '--build', 'build'): 'compile',
                 ('cmake', '-S', '.'): '', ('adb', 'install', 'a.apk'): 'device', ('adb', 'logcat'): '',
                 ('swift', 'build'): 'compile', ('python3', 'tool.py'): '', ('ninja',): 'compile',
                 ('pytest', '-q'): 'test', ('.venv/bin/python', '-m', 'unittest', 'discover'): 'test',
                 ('python3', '-m', 'build_manager.contracts'): 'test', ('python3', '-m'): '',
                 ('swift', 'test'): 'test'}
        for argv, expected in cases.items():
            self.assertEqual(scheduler.inferred_class(argv), expected, argv)
        phase = Phase('build', ('xcodebuild',), '/tmp')
        self.assertEqual(scheduler.phase_class(phase), 'compile')
        from dataclasses import replace
        self.assertEqual(scheduler.phase_class(replace(phase, work_class='none')), '')
        self.assertEqual(scheduler.phase_class(replace(phase, work_class='metal-check')), 'metal-check')
        # A cleanup frees what its run holds, so it never waits for a slot, whatever its class or effect.
        for work_class in ('', 'simulator'):
            self.assertEqual(scheduler.phase_class(replace(phase, kind='cleanup', effect='test', always=True,
                                                           work_class=work_class)), '')
        with self.assertRaisesRegex(ValueError, 'work class'):
            replace(phase, work_class='gpu')
        # A step that declares itself a test queues as one; a plan's default effect does not.
        script = Phase('suite', ('python3', 'run_suite.py'), '/tmp')
        self.assertEqual(scheduler.phase_class(replace(script, effect='test')), 'test')
        self.assertEqual(scheduler.phase_class(script), '')

    def test_a_busy_host_caps_the_parallel_tools_a_step_starts(self):
        from build_manager import Phase
        # A suite run inside a slot on a busy host inherits capped values; start from none.
        clean = {name: value for name, value in os.environ.items()
                 if name not in (scheduler.JOBS_ENVIRONMENT, *scheduler.JOB_VARIABLES, 'MAKEFLAGS', 'GRADLE_OPTS')}
        self.enterContext(mock.patch.dict(os.environ, clean, clear=True))
        self.enterContext(mock.patch.object(scheduler.host_load if hasattr(scheduler, 'host_load') else
                                            __import__('build_manager.host_load').host_load, 'cores', lambda: 16))
        build = Phase('build', ('xcodebuild', '-scheme', 'App', 'build'), '/tmp',
                      environment={'CMAKE_BUILD_PARALLEL_LEVEL': '2', 'MAKEFLAGS': '-k'})
        calm, jobs = scheduler.parallelism(build, self.directory, mode='normal')
        self.assertEqual((jobs, calm.argv, calm.environment[scheduler.JOBS_ENVIRONMENT]), (0, build.argv, '16'))
        self.assertNotIn('GRADLE_OPTS', calm.environment)
        capped, jobs = scheduler.parallelism(build, self.directory, mode='busy')
        self.assertEqual(jobs, 4)
        self.assertEqual(capped.argv, ('xcodebuild', '-jobs', '4', '-scheme', 'App', 'build'))
        values = capped.environment
        self.assertEqual((values['BUILD_MANAGER_JOBS'], values['CMAKE_BUILD_PARALLEL_LEVEL'], values['CARGO_BUILD_JOBS'],
                          values['PYTEST_XDIST_AUTO_NUM_WORKERS'], values['MAKEFLAGS']), ('4', '2', '4', '4', '-k -j4'))
        self.assertIn('-Dorg.gradle.workers.max=4', values['GRADLE_OPTS'])
        # A step's own -jobs, a query that builds nothing and a saved cap are respected.
        own = Phase('build', ('xcodebuild', '-jobs', '2', 'build'), '/tmp')
        self.assertEqual(scheduler.parallelism(own, self.directory, mode='busy')[0].argv, own.argv)
        listing = Phase('list', ('xcodebuild', '-list'), '/tmp')
        self.assertEqual(scheduler.parallelism(listing, self.directory, mode='busy')[0].argv, listing.argv)
        scheduler.configure(directory=self.directory, admission={'busy_jobs': 6})
        self.assertEqual(scheduler.parallelism(listing, self.directory, mode='busy')[1], 6)
        with self.assertRaisesRegex(ValueError, 'busy_jobs'):
            scheduler.configure(directory=self.directory, admission={'busy_jobs': -1})

    def test_steps_read_the_shared_host_reading_without_waiting_on_each_other(self):
        from build_manager.profiles import save_profile
        self.directory.mkdir(parents=True)
        save_profile(self.directory / scheduler.STATE, dict(mode='busy', load_per_core=2.0, pressure=1, sampled=1000.0),
                     allowed={'mode', 'load_per_core', 'pressure', 'sampled'})
        self.assertEqual(scheduler.current_mode(self.directory, clock=lambda: 1030.0), 'busy')
        # A stale reading is sampled again (host_state is the steady fixture here); no folder reads normal.
        self.assertEqual(scheduler.current_mode(self.directory, clock=lambda: 2000.0), 'normal')

    def test_project_patterns_class_unclassed_steps_and_plans_omit_an_empty_class(self):
        from build_manager import Phase, Plan
        plan = Plan('Fixture', 'Build', {}, (Phase('check-host-walk', ('python3', 'walk.py'), '/tmp'),
                                             Phase('build-host', ('python3', 'b.py'), '/tmp', work_class='io'),
                                             Phase('verify-retail', ('python3', 'v.py'), '/tmp')), '/tmp/w')
        self.assertNotIn('work_class', plan.data()['phases'][0])
        classed, sources = scheduler.classify(plan, {'check-host-*': 'metal-check', 'build-*': 'compile'})
        self.assertEqual([phase.work_class for phase in classed.phases], ['metal-check', 'io', 'io'])
        self.assertEqual(sources, {'check-host-walk': 'project', 'verify-retail': 'default'})
        self.assertEqual(Plan.from_data(classed.data()).phases[0].work_class, 'metal-check')
        from dataclasses import replace
        explained = scheduler.explain(replace(classed, adapter=dict(work_class_sources=sources)))
        self.assertEqual([(row['work_class'], row['source']) for row in explained],
                         [('metal-check', 'project'), ('io', 'adapter'), ('io', 'default')])
        # A project pattern overrides the Manager's default for the same step.
        self.assertEqual(scheduler.classify(plan, {'verify-*': 'none'})[0].phases[2].work_class, 'none')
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
        row = reports[0]['phases'][0]
        self.assertEqual(row['work_class'], 'compile')
        self.assertGreaterEqual(row['queued_seconds'], 0.5)
        from build_manager.api import summarize_run_report
        summary = summarize_run_report(reports[0], self.temp / 'run')['phases'][0]
        self.assertEqual((summary['work_class'], summary['queued_seconds']), ('compile', row['queued_seconds']))
        # slot --class compile -- build-manager run: the run's compile step reuses that slot.
        marker.unlink()
        self.holder()
        with mock.patch.object(HostResourceSlots, '__init__', here), \
                mock.patch.dict(os.environ, {scheduler.HELD_ENVIRONMENT: 'compile'}):
            report = Executor().run(plan, self.temp / 'nested')
        self.assertEqual(report['status'], 'passed', report)
        self.assertEqual(marker.read_text(), 'compile')


    def test_independent_checks_overlap_up_to_the_capacity_and_run_singly_on_a_busy_host(self):
        from build_manager import Executor, Phase, Plan
        from build_manager.resources import HostResourceSlots
        original = HostResourceSlots.__init__

        def here(slots, directory=None):
            original(slots, self.directory)

        def peak(name, together):
            """The most of six ready checks that overlapped; each waits for ``together`` to have started."""
            marks = self.temp / name
            marks.mkdir()
            code = ('import pathlib,sys,time;d=pathlib.Path(sys.argv[1]);began=time.time();'
                    '(d/(sys.argv[2]+".began")).touch();end=time.time()+20\n'
                    'while len(list(d.glob("*.began")))<int(sys.argv[3]) and time.time()<end: time.sleep(.02)\n'
                    'time.sleep(.2);(d/sys.argv[2]).write_text(f"{began} {time.time()}")')
            phases = tuple(Phase(f'check-{index}', (sys.executable, '-c', code, str(marks), str(index), str(together)),
                                 str(self.temp), effect='test', work_class='metal-check') for index in range(6))
            plan = Plan('Fixture', 'Build', {}, phases, str(self.temp / 'workspace'), max_workers=6)
            with mock.patch.object(HostResourceSlots, '__init__', here):
                report = Executor().run(plan, self.temp / f'{name}-run')
            self.assertEqual(report['status'], 'passed', report)
            spans = [tuple(map(float, (marks / str(index)).read_text().split())) for index in range(6)]
            return max(sum(began <= at < ended for began, ended in spans) for at, _ in spans)

        with mock.patch.object(os, 'cpu_count', lambda: 16):
            self.assertEqual(peak('normal', 4), 4)
            self.state = dict(mode='busy', load_per_core=2.0, pressure=1)
            self.assertEqual(peak('busy', 1), 1)


if __name__ == '__main__':
    unittest.main()
