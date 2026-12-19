# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Progress & results offers each retained build's launch on its card, in Artifacts and in the footer."""
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton

from build_manager import Phase, Plan, app_launch
from build_manager.ui import ManagerPanel
from test_app_launch import ios_app, mac_app, row
from test_ui import OtherProject


class LaunchUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / 'run'
        (self.output / 'artifacts').mkdir(parents=True)
        app_launch._detected.clear()
        patcher = patch.object(app_launch, 'host_issue', side_effect=lambda target, platform=None:
                               '' if target in ('macos', 'ios-simulator') else 'Built for Windows. Open it on a Windows PC.')
        patcher.start()
        self.addCleanup(patcher.stop)

    def panel(self, builds):
        phases = tuple(Phase(step, (sys.executable, '-c', 'pass'), str(self.root), effect='build', kind='build')
                       for step in builds)
        plan = Plan('Fixture', 'Build', {'commit': 'fixed'}, phases, str(self.root / 'workspace'), effect='build')
        report = dict(schema=1, status='passed', plan_identity=plan.identity,
                      phases=[row(step, *paths) for step, paths in builds.items()])
        plan.save(self.output / 'plan.json')
        (self.output / 'result.json').write_text(json.dumps(report))
        project = OtherProject(self.root)
        project.descriptor = {'name': 'Fixture'}
        panel = ManagerPanel(project)
        self.addCleanup(panel.close)
        panel.result = self.output / 'result.json'
        panel.initialize_results_workspace(plan, report['phases'])
        panel.run_view.complete(report)
        panel.update_run_actions()
        return panel

    def wait_idle(self, panel):
        deadline = time.monotonic() + 5
        while panel.launcher.running:
            self.qt_app.processEvents()
            time.sleep(.005)
            self.assertLess(time.monotonic(), deadline)
        self.qt_app.processEvents()

    def test_single_build_is_the_runs_next_step_and_opens_from_its_card(self):
        app = mac_app(self.output / 'artifacts' / 'mac.zip')
        panel = self.panel({'package-mac': [app]})
        button = panel.launch_build
        self.assertFalse(button.isHidden())
        self.assertEqual(button.text(), 'Launch Foo on this Mac')
        self.assertEqual(button.property('actionRole'), 'primary')
        self.assertTrue(panel.open_results.isHidden())
        cards = panel.run_view.results_workspace.flow.canvas.findChildren(QPushButton, 'cardAction')
        self.assertEqual([(card.text(), card.property('actionKey')) for card in cards], [('Launch app', 'package-mac')])
        with patch('build_manager.launch_ui.launch', return_value='Opened Foo on this Mac.') as launch:
            cards[0].click()
            self.wait_idle(panel)
        self.assertEqual(launch.call_args.args[0].path, str(app))
        self.assertEqual(panel.status.text(), 'Opened Foo on this Mac.')

    def test_several_builds_share_one_menu_and_each_card_opens_its_own(self):
        mac = mac_app(self.output / 'artifacts' / 'mac.zip')
        sim = ios_app(self.output / 'artifacts' / 'sim.zip')
        exe = self.output / 'artifacts' / 'Tool.exe'
        exe.write_bytes(b'MZ\x90')
        panel = self.panel({'package-mac': [mac], 'package-sim': [sim], 'package-win': [exe]})
        self.assertEqual(panel.launch_build.text(), 'Launch build…')
        actions = panel.launch_build.menu().actions()
        self.assertEqual([action.text() for action in actions], [
            'Launch Foo on this Mac', 'Open Sim Foo in iOS Simulator', 'Launch Tool on Windows — not on this computer'])
        self.assertEqual([action.isEnabled() for action in actions], [True, True, False])
        # All three steps share one card here: one button offers that card's builds.
        cards = [card for card in panel.run_view.results_workspace.flow.canvas.findChildren(QPushButton, 'cardAction')
                 if not card.isHidden()]
        self.assertEqual([card.text() for card in cards], ['Launch…'])
        with patch.object(panel.launcher, 'popup') as shown:
            cards[0].click()
        self.assertEqual([action.text() for action in shown.call_args.args[0].actions()],
                         ['Launch Foo on this Mac', 'Open Sim Foo in iOS Simulator'])
        with patch('build_manager.launch_ui.launch', return_value='Opened Sim Foo.') as launch:
            actions[1].trigger()
            self.assertFalse(panel.launch_build.menu().actions()[1].isEnabled())
            self.wait_idle(panel)
        self.assertEqual(launch.call_args.args[0].target, 'ios-simulator')
        self.assertTrue(panel.launch_build.menu().actions()[1].isEnabled())

    def test_each_card_gets_retry_first_then_its_own_build_or_a_choice(self):
        from types import SimpleNamespace
        from build_manager.grouped_workflow_ui import GroupedFlowView
        shown = {}
        flow = SimpleNamespace(plan=object(), canvas=SimpleNamespace(set_card_actions=shown.update), grouped=SimpleNamespace(
            members={'platform.macos': ['package-mac'], 'platform.ios': ['package-sim', 'package-ipad'],
                     'deliver.devices': ['prepare-device', 'install-ipad'], 'source': ['snapshot']}))
        retry = {'install-ipad': 'Retry install'}
        launch = {'package-mac': ('Launch app', 'tip'), 'package-sim': ('Open in Simulator', 'tip'),
                  'package-ipad': ('Open in Simulator', 'tip'), 'prepare-device': ('Launch app', 'tip')}
        GroupedFlowView.set_card_actions(flow, retry, launch, several=('Launch…', 'choose'))
        self.assertEqual(shown, {'platform.macos': (('Launch app', 'tip'), 'package-mac'),
                                 'platform.ios': (('Launch…', 'choose'), 'package-sim'),
                                 'deliver.devices': ('Retry install', 'install-ipad')})
        self.assertEqual(GroupedFlowView.card_steps(flow, 'package-ipad'), ('package-sim', 'package-ipad'))

    def test_artifacts_tab_opens_the_selected_build_and_explains_other_systems(self):
        mac = mac_app(self.output / 'artifacts' / 'mac.zip')
        exe = self.output / 'artifacts' / 'Tool.exe'
        exe.write_bytes(b'MZ\x90')
        panel = self.panel({'package-mac': [mac], 'package-win': [exe]})
        view = panel.run_view
        view.refresh_delivered()
        rows = {view.delivered.topLevelItem(i).text(0): view.delivered.topLevelItem(i)
                for i in range(view.delivered.topLevelItemCount())}
        view.delivered.setCurrentItem(rows['Tool.exe'])
        self.assertFalse(view.launch_artifact.isHidden())
        self.assertFalse(view.launch_artifact.isEnabled())
        self.assertIn('Windows PC', view.launch_artifact.toolTip())
        view.delivered.setCurrentItem(rows['mac.zip'])
        self.assertEqual(view.launch_artifact.text(), 'Launch Foo on this Mac')
        with patch('build_manager.launch_ui.launch', return_value='Opened Foo.') as launch, \
                patch.object(panel.launcher, 'error') as error:
            view.launch_artifact.click()
            self.wait_idle(panel)
        launch.assert_called_once()
        error.assert_not_called()
        self.assertIn('Launch Foo on this Mac', rows['mac.zip'].toolTip(0) if view.delivered.currentItem() is rows['mac.zip'] else
                      view.delivered.currentItem().toolTip(0))

    def test_selecting_a_step_in_list_or_map_offers_its_build_in_summary(self):
        mac = mac_app(self.output / 'artifacts' / 'mac.zip')
        sim = ios_app(self.output / 'artifacts' / 'sim.zip')
        panel = self.panel({'package-mac': [mac], 'package-sim': [sim]})
        view = panel.run_view
        self.assertTrue(view.selection_launch.isHidden())       # the footer covers the whole run
        view.select_phase('package-sim')
        self.assertFalse(view.selection_launch.isHidden())
        self.assertEqual(view.selection_launch.text(), 'Open Sim Foo in iOS Simulator')
        with patch('build_manager.launch_ui.launch', return_value='Opened Sim Foo.') as launch:
            view.selection_launch.click()
            self.wait_idle(panel)
        self.assertEqual(launch.call_args.args[0].target, 'ios-simulator')
        view.select_phase('')
        self.assertTrue(view.selection_launch.isHidden())

    def test_right_click_on_a_card_or_step_in_list_opens_its_builds(self):
        mac = mac_app(self.output / 'artifacts' / 'mac.zip')
        sim = ios_app(self.output / 'artifacts' / 'sim.zip')
        report = self.output / 'artifacts' / 'report.json'
        report.write_text('{}')
        panel = self.panel({'package-mac': [mac], 'package-sim': [sim], 'verify': [report]})
        workspace = panel.run_view.results_workspace
        tree = workspace.tasks
        card = tree.topLevelItem(0)
        steps = {card.child(i).data(0, Qt.ItemDataRole.UserRole): card.child(i) for i in range(card.childCount())}
        shown = []
        with patch.object(workspace, 'show_menu', side_effect=lambda menu, position: shown.append(
                [action.text() for action in menu.actions()])):
            for row in (card, steps['package-sim'], steps['verify']):
                workspace.task_menu(tree.visualItemRect(row).center())
        self.assertEqual(shown, [['Launch Foo on this Mac', 'Open Sim Foo in iOS Simulator'],
                                 ['Open Sim Foo in iOS Simulator']])      # no menu for a step without a build

    def test_right_click_in_artifacts_offers_the_build_beside_inspect(self):
        mac = mac_app(self.output / 'artifacts' / 'mac.zip')
        panel = self.panel({'package-mac': [mac]})
        view = panel.run_view
        view.refresh_delivered()
        row = view.delivered.topLevelItem(0)
        menus = []
        with patch.object(view.results_workspace, 'show_menu', side_effect=lambda menu, position: menus.append(
                {action.text(): action for action in menu.actions() if action.text()})), \
                patch('build_manager.launch_ui.launch', return_value='Opened Foo.') as launch:
            view.delivered_menu(view.delivered.visualItemRect(row).center())
            self.assertEqual(list(menus[0]), ['Inspect result', 'Launch Foo on this Mac'])
            menus[0]['Launch Foo on this Mac'].trigger()
            self.wait_idle(panel)
        launch.assert_called_once()

    def test_right_click_on_a_saved_run_in_home_opens_its_builds(self):
        from build_manager.home_ui import HomeView
        from build_manager.registry import Registry
        mac = mac_app(self.output / 'artifacts' / 'mac.zip')
        exe = self.output / 'artifacts' / 'Tool.exe'
        exe.write_bytes(b'MZ\x90')
        (self.output / 'result.json').write_text(json.dumps(dict(status='passed', phases=[
            row('package-mac', mac), row('package-win', exe)])))
        bare = self.root / 'bare'
        bare.mkdir()
        (bare / 'result.json').write_text(json.dumps(dict(status='failed', phases=[dict(id='x', status='failed')])))
        home = HomeView(Registry(self.root / 'registry'))
        self.addCleanup(home.stop)
        self.addCleanup(home.deleteLater)
        home.history_view.set_rows([
            dict(path=str(self.output / 'result.json'), status='passed', operation='Build', started_at=''),
            dict(path=str(bare / 'result.json'), status='failed', operation='Test', started_at='')])
        items = {home.history_view.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole):
                 home.history_view.tree.topLevelItem(i) for i in range(2)}
        menu = home.build_run_menu(items[str(self.output / 'result.json')])
        actions = {action.text(): action for action in menu.actions() if action.text()}
        self.assertEqual(list(actions), ['Open', 'Show in Finder' if sys.platform == 'darwin' else 'Show folder',
                                         'Open a build', 'Launch Foo on this Mac',
                                         'Launch Tool on Windows — not on this computer', 'Clean up this run…'])
        self.assertFalse(actions['Launch Tool on Windows — not on this computer'].isEnabled())
        with patch('build_manager.launch_ui.launch', return_value='Opened Foo on this Mac.'):
            actions['Launch Foo on this Mac'].trigger()
            deadline = time.monotonic() + 5
            while home.launcher.running:
                self.qt_app.processEvents()
                self.assertLess(time.monotonic(), deadline)
            self.qt_app.processEvents()
        self.assertEqual(home.launch_status.text(), 'Opened Foo on this Mac.')
        self.assertFalse(home.launch_status.isHidden())
        plain = [action.text() for action in home.build_run_menu(items[str(bare / 'result.json')]).actions()]
        self.assertNotIn('Open a build', plain)

    def test_right_click_on_a_project_in_home_offers_its_newest_builds(self):
        from build_manager.home_ui import HomeView
        from build_manager.registry import Registry
        mac = mac_app(self.output / 'artifacts' / 'mac.zip')
        sim = ios_app(self.output / 'artifacts' / 'sim.zip')
        (self.output / 'result.json').write_text(json.dumps(dict(status='passed', phases=[
            row('package-mac', mac), row('package-sim', sim)])))
        home = HomeView(Registry(self.root / 'registry'))
        self.addCleanup(home.stop)
        self.addCleanup(home.deleteLater)
        rows = [dict(path=str(self.output / 'result.json'), status='passed', operation='Build',
                     started_at='2026-12-01T00:00:00+00:00')]
        home.results.put(('fixture', rows, '', app_launch.latest_builds(rows)))
        home.history['fixture'] = None
        home.collect()
        menu = home.build_project_menu('fixture')
        actions = {action.text().split(' · ')[0]: action for action in menu.actions() if action.text()}
        self.assertEqual(list(actions), ['New run…', 'Project settings…', 'Launch or open a build',
                                         'Launch Foo on this Mac', 'Open Sim Foo in iOS Simulator'])
        self.assertIn(' ago', menu.actions()[-1].text())
        home.fill_build_menu(home.builds_menu, 'fixture')
        self.assertEqual(len(home.builds_menu.actions()), 2)
        with patch('build_manager.launch_ui.launch', return_value='Opened Sim Foo.') as launch:
            actions['Open Sim Foo in iOS Simulator'].trigger()
            deadline = time.monotonic() + 5
            while home.launcher.running:
                self.qt_app.processEvents()
                self.assertLess(time.monotonic(), deadline)
        self.assertEqual(launch.call_args.args[0].target, 'ios-simulator')
        self.assertEqual([action.text() for action in home.build_project_menu('other').actions()],
                         ['New run…', 'Project settings…'])
        home.fill_build_menu(home.builds_menu, 'other')
        self.assertEqual([action.text() for action in home.builds_menu.actions()], ['No builds in recent runs'])

    def test_failure_is_reported_and_the_build_can_be_tried_again(self):
        app = mac_app(self.output / 'artifacts' / 'mac.zip')
        panel = self.panel({'package-mac': [app]})
        with patch('build_manager.launch_ui.launch', side_effect=app_launch.LaunchError('macOS refused.')), \
                patch('build_manager.ui_components.show_error') as shown:
            panel.launch_build.click()
            self.wait_idle(panel)
        self.assertIn('macOS refused.', shown.call_args.args[2])
        self.assertEqual(panel.status.text(), 'Could not open Foo: macOS refused.')
        self.assertTrue(panel.launch_build.isEnabled())

    def test_runs_without_builds_show_no_launch(self):
        report = self.output / 'artifacts' / 'report.json'
        report.write_text('{}')
        panel = self.panel({'verify': [report]})
        self.assertTrue(panel.launch_build.isHidden())
        self.assertFalse(panel.open_results.isHidden())
        self.assertTrue(panel.run_view.launch_artifact.isHidden())
        self.assertEqual(panel.run_view.results_workspace.flow.canvas.findChildren(QPushButton, 'cardAction'), [])


if __name__ == '__main__':
    unittest.main()
