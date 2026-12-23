# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Real process overlap and cross-process host resource exclusion."""
import json
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread, Timer
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from build_manager import Executor,Phase,Plan
from process_rendezvous import rendezvous_argv


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(prefix='scheduler ');self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)

    def phase(self,name,*,dependencies=(),resources=None,code=None,always=False):
        target=self.root/(name+'.json')
        body=code or f'import time,json;from pathlib import Path;a=time.perf_counter_ns();time.sleep(.3);Path({str(target)!r}).write_text(json.dumps([a,time.perf_counter_ns()]))'
        return Phase(name,(sys.executable,'-c',body),str(self.root),dependencies=dependencies,resources=resources or {},always=always)

    def run_plan(self,phases,workers=2,event=lambda value:None):
        plan=Plan('Fixture','parallel',{},tuple(phases),str(self.root/'workspace'),max_workers=workers)
        return Executor(resource_directory=self.root/'resources',event=event).run(plan,self.root/'result')

    def times(self,name):return json.loads((self.root/(name+'.json')).read_text())

    def test_independent_branches_overlap_and_dependency_waits(self):
        phases = [replace(self.phase(name), argv=rendezvous_argv(self.root, name, peer))
                  for name, peer in (('a', 'b'), ('b', 'a'))]
        phases.append(self.phase('c', dependencies=('a', 'b')))
        result=self.run_plan(phases)
        self.assertEqual(result['status'],'passed')
        a,b,c=[self.times(name) for name in 'abc']
        self.assertLess(max(a[0],b[0]),min(a[1],b[1]));self.assertGreaterEqual(c[0],max(a[1],b[1]))

    def test_exclusive_resources_prevent_overlap_without_deadlock(self):
        events=[]
        result=self.run_plan([self.phase('a',resources={'device:fixture':1,'workspace:fixture':1}),
                              self.phase('b',resources={'workspace:fixture':1,'device:fixture':1})],event=events.append)
        self.assertEqual(result['status'],'passed')
        a,b=self.times('a'),self.times('b')
        self.assertTrue(a[1]<=b[0] or b[1]<=a[0])
        # A brief wait on the shared configuration lock may come first; the
        # contended slot is still the first declared resource in stable order.
        waiting=[event for event in events if event['type']=='waiting'
                 and event['resource']!='resource-configuration']
        self.assertTrue(waiting)
        self.assertEqual(waiting[0]['resource'],'device:fixture')
        self.assertEqual(waiting[0]['capacity'],1)

    def test_failure_blocks_consumer_and_cleanup_runs_once(self):
        result=self.run_plan([self.phase('fail',code='raise SystemExit(3)'),self.phase('independent'),
            self.phase('dependent',dependencies=('fail',)),self.phase('cleanup',code='print("owned cleanup")',always=True)])
        self.assertEqual([row['status'] for row in result['phases']],['failed','passed','skipped','passed'])

    def test_two_manager_processes_share_hostwide_device_lock(self):
        processes=[]
        for name in ('a','b'):
            phase=self.phase(name,resources={'device:cross-process-fixture':1})
            plan=Plan(name,'check',{},(phase,),str(self.root/(name+'-workspace')))
            path=self.root/(name+'-plan.json');plan.save(path)
            code='from build_manager import Executor,Plan;from pathlib import Path;import sys;r=Executor(resource_directory=sys.argv[3]).run(Plan.load(sys.argv[1]),sys.argv[2]);raise SystemExit(r["status"]!="passed")'
            processes.append(subprocess.Popen([sys.executable,'-c',code,str(path),str(self.root/(name+'-result')),str(self.root/'resources')],stdout=subprocess.PIPE,stderr=subprocess.PIPE))
        for process in processes:
            stdout,stderr=process.communicate(timeout=15);self.assertEqual(process.returncode,0,stderr.decode())
        a,b=self.times('a'),self.times('b');self.assertTrue(a[1]<=b[0] or b[1]<=a[0])

    def test_queue_time_for_a_busy_slot_does_not_spend_the_phase_budget(self):
        from build_manager.resources import HostResourceSlots

        directory = self.root / 'resources'
        requirement = {'device:queued-fixture': 1}
        held, release = Event(), Event()

        def hold_slot():
            with HostResourceSlots(directory).acquire(requirement, {}, cancelled=Event(), timeout=10):
                held.set()
                release.wait(10)

        holder = Thread(target=hold_slot); holder.start()
        self.addCleanup(holder.join, 10); self.addCleanup(release.set)
        self.assertTrue(held.wait(10))
        Timer(1.5, release.set).start()
        queued = replace(self.phase('queued', code='print("ran")', resources=requirement), timeout=1)
        plan = Plan('Fixture', 'queued', {}, (queued,), str(self.root / 'workspace'))
        result = Executor(resource_directory=directory).run(plan, self.root / 'result')
        self.assertEqual([row['status'] for row in result['phases']], ['passed'])

    def test_cancelled_resource_wait_never_launches_phase_and_still_admits_cleanup(self):
        from build_manager import resources as resource_module

        directory = self.root / 'resources'
        requirement = {'device:queued-fixture': 1}
        cancelled, ready, release, released = Event(), Event(), Event(), Event()
        waiting = []
        launches = []
        ordinary = self.phase('ordinary', code='print("ordinary")', resources=requirement)
        cleanup = self.phase('cleanup', code='print("cleanup")', dependencies=('ordinary',),
                             always=True, resources=requirement)
        commands = {phase.argv: phase.id for phase in (ordinary, cleanup)}
        if os.name == 'nt':
            from build_manager import windows_process
            constructor, constructor_name = windows_process, 'WindowsProcess'
        else:
            constructor, constructor_name = subprocess, 'Popen'
        original_launch = getattr(constructor, constructor_name)

        def hold_slot():
            with resource_module.HostResourceSlots(directory).acquire(
                    requirement, {}, cancelled=Event(), timeout=10):
                ready.set()
                release.wait(10)
            released.set()

        def cancel_and_release(_delay):
            cancelled.set()
            release.set()
            self.assertTrue(released.wait(5))

        def record_launch(argv, **options):
            if tuple(argv) in commands:
                launches.append(commands[tuple(argv)])
            return original_launch(argv, **options)

        def event(value):
            if value.get('type') == 'waiting':
                waiting.append(value['phase'])

        holder = Thread(target=hold_slot)
        holder.start()
        try:
            self.assertTrue(ready.wait(5))
            plan = Plan('Fixture', 'Queued cancellation', {}, (ordinary, cleanup), str(self.root / 'workspace'))
            clock = SimpleNamespace(monotonic=time.monotonic, sleep=cancel_and_release)
            with patch.object(resource_module, 'time', clock), \
                    patch.object(constructor, constructor_name, side_effect=record_launch):
                result = Executor(cancelled=cancelled, resource_directory=directory, event=event).run(
                    plan, self.root / 'result')
        finally:
            release.set()
            holder.join(10)

        self.assertFalse(holder.is_alive())
        self.assertEqual(waiting, ['ordinary'])
        self.assertEqual(launches, ['cleanup'])
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual([(row['status'], row['launch_state']) for row in result['phases']],
                         [('cancelled', 'not_started'), ('passed', 'started')])

    def test_cancelled_plan_admits_cleanup_under_its_plan_resource(self):
        from build_manager.resources import HostResourceSlots

        directory = self.root / 'resources'
        requirement = {'device:plan-fixture': 1}
        cancelled = Event()
        cancelled.set()
        ordinary = self.phase('ordinary', code='raise SystemExit(7)')
        cleanup = self.phase('cleanup', code='print("cleanup")', dependencies=('ordinary',), always=True)
        plan = Plan('Fixture', 'Cancelled plan', {}, (ordinary, cleanup), str(self.root / 'workspace'),
                    resources=requirement)
        plan_lock_was_held = []

        def event(value):
            if value.get('id') != 'cleanup' or value.get('status') != 'running' or not value.get('log'):
                return
            with self.assertRaisesRegex(RuntimeError, 'timed out'):
                with HostResourceSlots(directory).acquire(requirement, {}, cancelled=Event(), timeout=0):
                    self.fail('Cleanup ran without its plan resource')
            plan_lock_was_held.append(True)

        result = Executor(cancelled=cancelled, resource_directory=directory, event=event).run(
            plan, self.root / 'result')
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual([row['status'] for row in result['phases']], ['skipped', 'passed'])
        self.assertEqual(plan_lock_was_held, [True])

    def test_parallel_cancellation_retires_descendants_then_owned_cleanup(self):
        cancelled=Event();started=set();timer=Timer(.1,cancelled.set)
        def event(value):
            if value.get('status')=='running':
                started.add(value['id'])
                if started=={'a','b'}:timer.start()
        code='import subprocess,sys,time;subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"]);time.sleep(30)'
        phases=(self.phase('a',code=code),self.phase('b',code=code),self.phase('cleanup',always=True,code='print("only owned cleanup")'))
        plan=Plan('Fixture','cancel',{},phases,str(self.root/'workspace'),max_workers=2)
        try:
            result=Executor(cancelled=cancelled,event=event,resource_directory=self.root/'resources').run(plan,self.root/'result')
        finally:timer.cancel()
        self.assertEqual(result['status'],'cancelled')
        self.assertEqual([row['status'] for row in result['phases']],['cancelled','cancelled','passed'])
        self.assertLess(result['seconds'],5)

    def test_simultaneous_build_allocations_use_one_project_counter(self):
        path=self.root/'numbers.json'
        code='from build_manager.versions import reserve_build_number;import sys;print(reserve_build_number(sys.argv[1],maximum=100))'
        processes=[subprocess.Popen([sys.executable,'-c',code,str(path)],stdout=subprocess.PIPE,stderr=subprocess.PIPE) for _ in range(4)]
        values=[]
        for process in processes:
            stdout,stderr=process.communicate(timeout=15);self.assertEqual(process.returncode,0,stderr.decode());values.append(int(stdout))
        self.assertEqual(sorted(values),[1,2,3,4])

    def test_scoped_cleanup_does_not_wait_for_an_unrelated_platform(self):
        marker=self.root/'cleanup-finished'
        unrelated=('from pathlib import Path;import time;deadline=time.monotonic()+4\n'
                   f'while not Path({str(marker)!r}).exists():\n'
                   '    assert time.monotonic()<deadline, "Scoped cleanup waited for unrelated work"\n'
                   '    time.sleep(.01)')
        cleanup=f'from pathlib import Path;Path({str(marker)!r}).write_text("done")'
        result=self.run_plan([self.phase('owned',code='pass'),self.phase('other-platform',code=unrelated),
            self.phase('owned-cleanup',dependencies=('owned',),always=True,code=cleanup)])
        self.assertEqual(result['status'],'passed')
        self.assertTrue(marker.exists())

    def test_branch_cleanup_can_unblock_next_sequential_device(self):
        phases=(self.phase('first'),self.phase('first-cleanup',dependencies=('first',),always=True,code='print("retired first device")'),
                self.phase('next',dependencies=('first-cleanup',)))
        result=self.run_plan(phases)
        self.assertEqual(result['status'],'passed')
        self.assertEqual([row['id'] for row in result['phases']],['first','first-cleanup','next'])
