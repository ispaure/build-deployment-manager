# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Which project uses each running simulator, and reading its screen."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from build_manager import running_devices

A, B, C, D = ('%08d-0000-0000-0000-000000000000' % n for n in range(1, 5))
PROJECTS = {'one': dict(name='One', project_id='org.one', root='/work/one'),
            'two': dict(name='Two', project_id='org.two', root='/work/one-more')}


class AttributionTests(unittest.TestCase):
    def test_a_lease_a_running_app_or_a_tool_names_the_project(self):
        rows = [dict(id=udid) for udid in (A, B, C, D)]
        running_devices.attribute(rows, PROJECTS, owners={}, leases=[
            dict(udid=A, state='active', project_id='org.one', purpose='UI check'),
            dict(udid=D, state='interrupted', project_id='org.one')],
            apps={B: {'org.two.app': 'Two'}}, bundles={'org.two.app': 'two'},
            commands=['python /work/one-more/check.py ' + C])
        self.assertEqual([row['projects'] for row in rows], [['one'], ['two'], ['two'], []])
        self.assertEqual((rows[0]['purpose'], rows[1]['running']), ('UI check', ['Two']))

    def test_running_apps_come_from_the_simulators_own_processes(self):
        app = f'/Users/x/Library/Developer/CoreSimulator/Devices/{A}/data/Containers/Bundle/Application/Z/My Game.app/'
        rows = [(1, 'Game', app + 'Game --play'), (2, 'grep', 'grep ' + app)]
        self.assertEqual(running_devices.running_apps(rows, read=lambda folder: 'org.game'), {A: {'org.game': 'My Game'}})
        self.assertEqual(running_devices.system_name('iOS-27-3'), 'iOS 27.3')


class ScreenTests(unittest.TestCase):
    def test_a_folding_phone_shows_its_lit_screen_first(self):
        message = 'Specify one with --display:\n    --display=3  LCD-1 2007x2853\n    --display=1  LCD 1398x2034\n'

        def run(argv, **_):
            display = next((value for value in argv if value.startswith('--display=')), None)
            if display:
                Path(argv[-1]).write_bytes(b'x' * (10 if display.endswith('3') else 1000))
            return SimpleNamespace(returncode=0, stderr=message)
        image, displays = running_devices.screenshot(dict(kind='simulator', id=A), run=run)
        self.assertEqual((len(image), [number for number, _ in displays]), (1000, [1, 3]))

    def test_a_stopped_simulator_says_so(self):
        with self.assertRaisesRegex(running_devices.Gone, 'no longer running'):
            running_devices.screenshot(dict(kind='simulator', id=A),
                                       run=lambda *_, **__: SimpleNamespace(returncode=1, stderr='Invalid device'))


if __name__ == '__main__':
    unittest.main()
