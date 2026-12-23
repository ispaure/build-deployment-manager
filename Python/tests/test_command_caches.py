# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Declared checkout caches of a command project: listed, kept, removed, and guarded by writers."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from build_manager.bridge import ProjectBridge
from build_manager.cli import main
from build_manager.command_project import normalize
from build_manager.registry import Registry
from build_manager.workflow_presentation import effect_label


HOLD = '''
import sys, threading, time
from build_manager.resources import HostResourceSlots
name = sys.argv[1]
with HostResourceSlots().acquire({name: 1}, {name: 1}, cancelled=threading.Event(), timeout=0):
    print('held', flush=True)
    time.sleep(60)
'''


class CommandCacheTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = folder / 'game'
        (self.root / 'Assets').mkdir(parents=True)
        (self.root / 'Assets/scene.txt').write_text('scene')
        self.registry = Registry(folder / 'private')
        step = lambda effect: dict(id='run', effect=effect, argv=[sys.executable, '-B', '-c', 'print("ok")'])
        self.data = dict(schema=1, adapter_api=1, project_id='fixture.caches.' + folder.name, name='Game',
                         results='tmp/build-manager/runs',
                         commands=dict(source=['Assets'], operations={
                             'Build': [step('build')], 'Update Game Files': [step('maintain')],
                             'Check': [step('test')]}),
                         command_caches=dict(paths=['tmp/build/Library', 'tmp/build/toolchains/*'],
                                             keep=['tmp/build/toolchains/current-*'],
                                             operations=['Build', 'Update Game Files']))
        (self.root / 'build-project.json').write_text(json.dumps(self.data))
        for name in ('tmp/build/Library/imported', 'tmp/build/toolchains/old-2022/bin',
                     'tmp/build/toolchains/current-6000/bin'):
            (self.root / name).mkdir(parents=True)
            (self.root / name / 'data').write_text('cache')
        self.key = self.cli('add', self.root)['registration']
        self.slot = 'project-caches:' + self.data['project_id']

    def cli(self, *argv, code=0):
        stream = StringIO()
        with redirect_stdout(stream):
            status = main(['--registry', str(self.registry.directory), *map(str, argv)])
        row = json.loads(stream.getvalue().splitlines()[-1])
        self.assertEqual(status, code, row)
        return row

    def caches(self):
        return {row['name']: row for row in self.cli('storage', '--project', self.key)['entries']
                if row['group'] == 'Project caches'}

    def test_declared_caches_are_listed_kept_and_removed_without_command_storage(self):
        rows = self.caches()
        self.assertEqual(set(rows), {'tmp/build/Library', 'tmp/build/toolchains/old-2022',
                                     'tmp/build/toolchains/current-6000'})
        self.assertEqual(rows['tmp/build/Library']['category'], 'Rebuildable caches')
        self.assertFalse(rows['tmp/build/Library']['protected'])
        self.assertIn('Kept by the project', rows['tmp/build/toolchains/current-6000']['protected'])
        # Clean up caches… and bulk cleanup recommend exactly the unprotected entries.
        from build_manager.storage_cleanup import recommended_caches
        from build_manager.storage_inventory import gather
        bridge = ProjectBridge(self.registry, self.key)
        snapshot = gather(bridge, measure=False)
        self.assertEqual({Path(row['path']).relative_to(self.root).as_posix()
                          for row in recommended_caches(bridge, snapshot)},
                         {'tmp/build/Library', 'tmp/build/toolchains/old-2022'})
        result = self.cli('storage', '--project', self.key, '--delete', 'Project caches=tmp/build/Library',
                          '--delete', 'Project caches=tmp/build/toolchains/old-2022', '--confirm')
        self.assertCountEqual(result['removed'], [str(self.root / 'tmp/build/Library'),
                                                  str(self.root / 'tmp/build/toolchains/old-2022')])
        self.assertTrue((self.root / 'tmp/build/toolchains/current-6000/bin/data').is_file())
        self.assertTrue((self.root / 'Assets/scene.txt').is_file())
        kept = self.cli('storage', '--project', self.key, '--delete',
                        'Project caches=tmp/build/toolchains/current-6000', '--confirm')
        self.assertEqual(kept['removed'], [])
        self.assertIn('Kept by the project', kept['skipped'][0])
        self.assertTrue((self.root / 'tmp/build/toolchains/current-6000').is_dir())

    def test_writer_runs_hold_the_cache_slot_and_removal_waits_for_none(self):
        bridge = ProjectBridge(self.registry, self.key)
        build = bridge.make_plan('Build', 'host', 'Local')
        self.assertEqual((build.resources, build.capacities), ({self.slot: 1}, {self.slot: 1}))
        self.assertEqual(bridge.make_plan('Check', 'host', 'Local').resources, {})
        update = bridge.make_plan('Update Game Files', 'host', 'Local')
        self.assertEqual(update.resources, {self.slot: 1})
        self.assertEqual(update.effect, 'maintain')
        self.assertEqual(effect_label(update.phases[0], update), 'Update local files')
        # A run holds the slot in its own process, as the executor does.
        holder = subprocess.Popen([sys.executable, '-c', HOLD, self.slot], stdout=subprocess.PIPE, text=True,
                                  env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), 'held')
        try:
            rows = self.caches()
            self.assertTrue(all('In use by a running operation' in row['protected'] for row in rows.values()))
            outcome = bridge.call('delete_storage', selections={'Project caches': ['tmp/build/Library']})
            self.assertEqual(outcome['removed'], [])
            self.assertIn('In use by a running operation', outcome['skipped'][0])
        finally:
            holder.kill()
            holder.wait()
        self.assertFalse(self.caches()['tmp/build/Library']['protected'])
        self.assertTrue((self.root / 'tmp/build/Library/imported/data').is_file())

    def test_maintenance_names_the_missing_command_storage(self):
        from build_manager.api import ManagerAPI
        plan = ProjectBridge(self.registry, self.key).make_plan('Check', 'host', 'Local')
        result = ManagerAPI(self.registry.directory).storage_maintenance(plan, output=self.root / 'tmp/run')
        self.assertEqual(result['status'], 'unavailable')
        self.assertIn('declares no command_storage', result['message'])
        self.assertIn('"generated": {"Build"', result['message'])

    def test_declarations_cannot_reach_source_results_or_git(self):
        for paths, message in ((['Assets/Cache'], 'overlaps'), (['tmp/*'], 'overlaps'),
                               (['.git/lfs'], 'overlaps'), (['tmp/*/Library'], 'last component'),
                               (['../elsewhere'], 'last component')):
            with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, message):
                normalize(dict(self.data, command_caches=dict(paths=paths)))
        with self.assertRaisesRegex(ValueError, 'declared command or test-route operations'):
            normalize(dict(self.data, command_caches=dict(paths=['tmp/build/Library'], operations=['Ship'])))
        with self.assertRaisesRegex(ValueError, 'Example'):
            normalize(dict(self.data, command_caches=dict(caches=['tmp/build'])))
        with self.assertRaisesRegex(ValueError, 'test/build/inspect/maintain'):
            normalize(dict(self.data, commands=dict(source=['Assets'], operations={
                'Ship': [dict(id='ship', effect='upload', argv=['true'])]})))


if __name__ == '__main__':
    unittest.main()
