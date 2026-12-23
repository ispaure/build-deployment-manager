# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Independent run documents use the pinned commonUtils docking lifecycle."""
import json
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QTreeWidgetItem
import test_toolbar_goals_ui as fixture
from test_journeys import integrated


class RunWorkspaceTests(unittest.TestCase):
    setUpClass = classmethod(fixture.ToolbarGoalTests.setUpClass.__func__)
    setUp = fixture.ToolbarGoalTests.setUp

    def pump(self):
        for _ in range(5):
            self.app.processEvents()

    def test_last_attached_run_cannot_detach_and_tabs_keep_independent_state(self):
        window, first = self.window, self.panel
        window.show()
        window.show_runs()
        self.pump()
        workspace = window.run_workspace
        dock = workspace.docks[0]
        self.assertFalse(workspace.can_move_tab(dock))
        self.assertIsNone(workspace.detach_dock(dock))
        first.revision.setText('first-branch')
        first.run_view.reset(integrated(self.root))
        second = workspace.request_new_view()
        self.assertIs(window.panel, second)
        self.assertIsNot(first.session, second.session)
        second.revision.setText('second-branch')
        self.assertEqual(first.revision.text(), 'first-branch')
        self.assertIsNotNone(first.run_view.plan)
        self.assertIsNone(second.run_view.plan)
        self.assertTrue(workspace.can_move_tab(dock))
        detached = workspace.detach_dock(dock)
        self.assertIsNotNone(detached)
        self.pump()
        self.assertIs(first.action_footer.parentWidget(), first)
        self.assertTrue(detached.isAncestorOf(first.action_footer))
        self.assertFalse(workspace.can_move_tab(workspace.docks[0]))
        self.assertTrue(detached.workspace.return_to_main(dock))
        self.pump()
        self.assertEqual(len(workspace.docks), 2)
        workspace._activate(dock)
        self.assertIs(window.panel, first)
        self.assertIs(window.saved_presets, first.saved_presets)

    def test_history_opens_another_tab_without_changing_the_draft(self):
        window, first = self.window, self.panel
        plan = integrated(self.root)
        directory = self.root / 'retained'
        directory.mkdir()
        plan.save(directory / 'plan.json')
        result = directory / 'result.json'
        result.write_text(json.dumps(dict(schema=1, status='passed', phases=[], plan_identity=plan.identity)))
        item = QTreeWidgetItem(['Retained result'])
        item.setData(0, Qt.ItemDataRole.UserRole, str(result))
        first.history.addTopLevelItem(item)
        first.revision.setText('keep-this-draft')
        first.open_history(item)
        self.assertEqual(len(window.run_workspace.docks), 2)
        self.assertIsNone(first.result)
        self.assertEqual(first.revision.text(), 'keep-this-draft')
        deadline = time.monotonic() + 5
        while window.panel.retained_job is not None:
            self.app.processEvents()
            time.sleep(.002)
            self.assertLess(time.monotonic(), deadline)
        self.assertEqual(window.panel.result, result)
        self.assertEqual(window.panel.stages.currentIndex(), 2)
        self.assertEqual(window.panel.stage_tabs.currentIndex(), 2)
        self.assertEqual(window.panel.run_view.outcome, 'passed')

    def test_home_lists_projects_and_opens_runs_and_saved_runs_in_tabs(self):
        window, first = self.window, self.panel
        window.show_home()
        window.show()
        self.pump()
        self.assertEqual((window.pages.currentWidget(), window.home_tabs.currentWidget()), (window.home_tabs, window.home))
        key = first.project_key
        self.assertEqual(window.home.key(), key)
        self.assertFalse(first.past_runs.isVisibleTo(first))
        self.assertTrue(window.runs_button.isHidden())
        self.assertEqual(window.home.new_run_menu.actions()[0].text(), 'Custom run')
        self.assertEqual((window.home.space_button.text(), window.home.cleanup_button.text()),
                         ('Disk space…', 'Clean up…'))
        self.assertTrue(window.home.open_saved_button.isHidden())
        # New run opens in a window of its own without a tab header; asking again raises it.
        run = window.open_new_run(key)
        self.assertIsNot(run, first)
        self.assertIsNot(run.window(), window)
        self.assertEqual(len(window.run_workspace.detached_windows), 1)
        # The window works on this project only, titled by project and preset.
        self.assertTrue(run.project_bar.isHidden())
        name = window.registry.read()['projects'][key]['name']
        self.assertEqual(run.window().windowTitle(), f'{name} (Custom run)')
        self.assertEqual([action.text() for action in window.home.more_button.menu().actions() if action.text()],
                         ['Locate moved checkout…', 'Remove from this list…'])
        self.assertIs(window.open_new_run(key), run)
        self.assertEqual(len(window.run_workspace.detached_windows), 1)
        self.assertEqual((window.pages.currentWidget(), window.home_tabs.currentWidget()), (window.home_tabs, window.home))
        window.update_home()
        # Only runs in their own windows count as open; the hidden tab does not.
        self.assertEqual([entry[1] for entry in window.home.running[key]], ['Not started'])
        # A saved run opens in another window without touching the new run.
        plan = integrated(self.root)
        directory = self.root / 'retained-home'
        directory.mkdir()
        plan.save(directory / 'plan.json')
        result = directory / 'result.json'
        result.write_text(json.dumps(dict(schema=1, status='passed', phases=[], plan_identity=plan.identity)))
        run.revision.setText('keep-this-draft')
        saved = window.open_saved_run(key, str(result))
        self.assertNotIn(saved, (first, run))
        self.assertEqual(len(window.run_workspace.detached_windows), 2)
        self.assertIs(window.open_saved_run(key, str(result)), saved)
        self.assertEqual(run.revision.text(), 'keep-this-draft')
        deadline = time.monotonic() + 5
        while saved.retained_job is not None:
            self.app.processEvents()
            time.sleep(.002)
            self.assertLess(time.monotonic(), deadline)
        self.assertEqual(saved.result, result)
        window.update_home()
        self.assertIn('Viewing results', [entry[1] for entry in window.home.running[key]])
        # The search narrows the project list.
        window.home.search.setText('no such project')
        self.assertTrue(all(window.home.projects.item(i).isHidden() for i in range(window.home.projects.count())))
        window.home.search.clear()

    def test_saved_run_in_progress_elsewhere_updates_live_and_reloads_when_finished(self):
        window, first = self.window, self.panel
        key = first.project_key
        plan = integrated(self.root)
        directory = self.root / 'running-elsewhere'
        directory.mkdir()
        plan.save(directory / 'plan.json')
        result = directory / 'result.json'
        phase = plan.phases[0].id
        def write(status, phases):
            result.write_text(json.dumps(dict(schema=1, status=status, phases=phases, plan_identity=plan.identity)))
        write('running', [])
        saved = window.open_saved_run(key, str(result))
        def settle():
            deadline = time.monotonic() + 5
            while saved.retained_job is not None:
                self.app.processEvents()
                time.sleep(.002)
                self.assertLess(time.monotonic(), deadline)
        settle()
        self.assertTrue(saved.follow_timer.isActive())
        self.assertIn('Live', saved.run_view.saved_context.text())
        # The other process saves progress: the step appears without a full reload.
        write('running', [dict(id=phase, required=True, status='running')])
        saved.followed['mtime'] = -1
        saved.refresh_followed_run()
        self.assertEqual(saved.run_view.facts[phase]['status'], 'running')
        # It finishes: the record is read again in full and following stops.
        write('passed', [dict(id=phase, required=True, status='passed', seconds=1.0)])
        saved.followed['mtime'] = -1
        saved.refresh_followed_run()
        settle()
        self.assertFalse(saved.follow_timer.isActive())
        self.assertEqual(saved.run_view.outcome, 'passed')
        self.assertNotIn('Live', saved.run_view.saved_context.text())

    def test_background_busy_tab_does_not_block_other_tabs_project_choices_or_close_safety(self):
        window, first = self.window, self.panel
        second = window.run_workspace.request_new_view()
        first.set_busy(True)
        self.assertTrue(window.projects.isEnabled())
        self.assertFalse(first.projects.isEnabled())
        self.assertIs(window.panel, second)
        self.assertFalse(first.prepare_close())
        with patch('build_manager.app.QMessageBox.question', return_value=QMessageBox.StandardButton.No):
            self.assertFalse(window.close())
        self.assertFalse(first.closing)
        first.set_busy(False)
        self.assertTrue(window.projects.isEnabled())

    def test_saved_failure_starts_on_summary_and_return_preserves_current_draft(self):
        window, first = self.window, self.panel
        window.show()
        self.pump()
        plan = integrated(self.root)
        directory = self.root / 'earlier-failure'
        directory.mkdir()
        plan.save(directory / 'plan.json')
        result = directory / 'result.json'
        result.write_text(json.dumps(dict(schema=1, status='failed', plan_identity=plan.identity,
            phases=[dict(id=plan.phases[0].id, status='failed', error='Earlier fixture gate failed.')])))
        item = QTreeWidgetItem(['Earlier failure'])
        item.setData(0, Qt.ItemDataRole.UserRole, str(result))
        first.history.addTopLevelItem(item)
        first.revision.setText('keep-current-draft')
        first.open_history(item)
        saved = window.panel
        deadline = time.monotonic() + 5
        while saved.retained_job is not None:
            self.app.processEvents()
            time.sleep(.002)
            self.assertLess(time.monotonic(), deadline)
        self.assertIs(saved.run_view.tabs.currentWidget(), saved.run_view.summary_page)
        self.assertIn('Earlier fixture gate failed', saved.run_view.outcome_view.message.text())
        self.assertEqual(saved.active_diagnostic_context['preset'], 'Not recorded')
        saved.run_view.show_logs(plan.phases[0].id)
        saved.current_run.click()
        self.assertIs(window.panel, first)
        self.assertEqual(first.revision.text(), 'keep-current-draft')
        self.assertIsNone(first.result)
        first.open_history(item)
        self.pump()
        self.assertIs(window.panel, saved)
        self.assertIs(saved.run_view.tabs.currentWidget(), saved.run_view.output)

    def test_closing_active_detached_run_restores_main_window_actions(self):
        window, first = self.window, self.panel
        workspace = window.run_workspace
        workspace.request_new_view()
        detached = workspace.detach_dock(workspace.docks[1])
        self.pump()
        detached.workspace._activate(detached.workspace.docks[0])
        self.assertIsNot(window.panel, first)
        self.assertTrue(detached.close())
        self.pump()
        self.assertIs(window.panel, first)
        self.assertIs(window.saved_presets, first.saved_presets)
        self.assertEqual(len(workspace.all_docks), 1)

    def test_closing_window_retires_detached_runs(self):
        window = self.window
        workspace = window.run_workspace
        second = workspace.request_new_view()
        detached = workspace.detach_dock(workspace.docks[1])
        self.pump()
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.assertTrue(window.close())
        self.pump()
        self.assertTrue(second.closing)
        from shiboken6 import isValid
        self.assertTrue(not isValid(detached) or not detached.isVisible())

    def test_tabs_own_project_controls_and_project_change_preserves_siblings(self):
        window, first = self.window, self.panel
        window.show()
        first.revision.setText('preserve-first-draft')
        first.run_view.reset(integrated(self.root))
        workspace = window.run_workspace
        first_dock = workspace.docks[0]
        second = workspace.request_new_view()
        second_dock = next(dock for dock in workspace.docks if dock.widget() is second)
        for panel in (first, second):
            for control in (panel.projects, panel.project_settings, panel.more):
                self.assertTrue(panel.isAncestorOf(control))
        second.projects.setCurrentIndex(second.projects.findData('two'))
        changed = second_dock.widget()
        self.assertIsNot(changed, second)
        self.assertIs(window.panel, changed)
        self.assertEqual(changed.project_key, 'two')
        self.assertEqual(first.project_key, 'one')
        self.assertEqual(first.revision.text(), 'preserve-first-draft')
        self.assertIsNotNone(first.run_view.plan)
        self.assertIsNone(changed.run_view.plan)
        self.assertEqual(len(workspace.docks), 2)
        self.assertIs(workspace.docks[0], first_dock)
        self.assertIs(first_dock.widget(), first)
        self.assertIn('two', second_dock.windowTitle())
        first_dock.raise_()
        self.pump()
        workspace._activate(first_dock)
        self.assertIs(window.projects, first.projects)
        self.assertEqual(window.projects.currentData(), 'one')
        with patch.object(first, 'edit_settings') as first_settings, patch.object(changed, 'edit_settings') as other_settings:
            second_dock.raise_()
            self.pump()
            workspace._activate(second_dock)
            first.project_settings.click()
            first_settings.assert_called_once()
            other_settings.assert_not_called()
        with patch.object(first, 'request_connection_check_plan') as first_verify, patch.object(changed, 'request_connection_check_plan') as other_verify:
            window.project_settings_actions(first)['Test connections…'][0]()
            first_verify.assert_called_once()
            other_verify.assert_not_called()

    def test_detached_tab_keeps_toolbar_and_new_tabs_use_its_project(self):
        window, first = self.window, self.panel
        workspace = window.run_workspace
        second = workspace.request_new_view()
        second.projects.setCurrentIndex(second.projects.findData('two'))
        dock = next(dock for dock in workspace.docks if dock.widget().project_key == 'two')
        detached = workspace.detach_dock(dock)
        self.pump()
        second = dock.widget()
        self.assertTrue(detached.isAncestorOf(second.projects))
        workspace._activate(workspace.docks[0])
        third = detached.workspace.request_new_view()
        self.assertEqual(third.project_key, 'two')
        self.assertEqual(first.project_key, 'one')
        second.projects.setCurrentIndex(second.projects.findData('one'))
        self.assertIs(dock.workspace, detached.workspace)
        self.assertEqual(dock.widget().project_key, 'one')
        self.assertEqual(third.project_key, 'two')
        self.assertTrue(detached.isAncestorOf(dock.widget().more))
        self.pump()
        self.assertIsNot(first, dock.widget())

    def test_closing_run_windows_keeps_running_work_and_asks_before_discarding_a_draft(self):
        window = self.window
        window.show_home(); window.show(); self.pump()
        key = window.home.key()
        # An untouched draft closes without asking.
        run = window.open_new_run(key); self.pump()
        with patch.object(QMessageBox, 'exec') as ask:
            run.window().close(); self.pump()
        ask.assert_not_called()
        self.assertEqual(window.run_workspace.detached_windows, [])
        # A draft with choices asks; Keep editing leaves it open.
        run = window.open_new_run(key); self.pump()
        next(iter(run.configuration.platform_checks.values())).setChecked(True)
        run_window = run.window()
        with patch.object(QMessageBox, 'exec'), patch.object(QMessageBox, 'clickedButton', return_value=None):
            run_window.close(); self.pump()
        self.assertTrue(run_window.isVisible())
        self.assertTrue(window.draft_changed(run))
        # A running run keeps going: the window hides and stays under Open runs.
        run.set_busy(True)
        self.addCleanup(lambda: run.set_busy(False) if run.is_busy else None)
        with patch.object(QMessageBox, 'exec') as ask:
            run_window.close(); self.pump()
        ask.assert_not_called()
        self.assertFalse(run_window.isVisible())
        self.assertIn(run_window, window.run_workspace.detached_windows)
        self.assertEqual(window.run_state(run), 'Running')
        self.assertIn(key, window.home.running)
        window.show_run_view(run); self.pump()
        self.assertTrue(run_window.isVisible())
        # Once a hidden run ends, its window closes; the run is in history.
        run_window.close(); self.pump()
        run.set_busy(False); self.pump()
        self.assertNotIn(run_window, window.run_workspace.detached_windows)

    def test_quitting_can_leave_runs_going_on_their_own(self):
        window, run = self.window, self.panel
        run.set_busy(True)
        self.addCleanup(lambda: run.set_busy(False) if run.is_busy else None)
        keep = lambda box: next(button for button in box.buttons() if button.text() == 'Quit and keep running')
        with patch.object(type(window), 'run_can_outlive', staticmethod(lambda panel: True)), \
                patch.object(QMessageBox, 'exec'), patch.object(QMessageBox, 'clickedButton', keep), \
                patch.object(run, 'cancel_operation') as cancel:
            window.close(); self.pump()
        cancel.assert_not_called()
        self.assertTrue(run.released_run)
        self.assertFalse(run.is_busy)

    def test_busy_project_is_locked_while_an_idle_tab_can_change_project(self):
        window, first = self.window, self.panel
        second = window.run_workspace.request_new_view()
        dock = next(dock for dock in window.run_workspace.docks if dock.widget() is second)
        first.set_busy(True)
        self.addCleanup(lambda: first.set_busy(False))
        self.assertFalse(first.projects.isEnabled())
        self.assertTrue(second.projects.isEnabled())
        second.projects.setCurrentIndex(second.projects.findData('two'))
        self.assertTrue(first.is_busy)
        self.assertEqual(first.project_key, 'one')
        self.assertEqual(dock.widget().project_key, 'two')
        self.assertTrue(dock.widget().more.isEnabled())
        first.projects.setCurrentIndex(first.projects.findData('two'))
        self.assertEqual(first.projects.currentData(), 'one')
        self.assertIs(window.run_workspace.docks[0].widget(), first)

    def test_failed_project_change_keeps_original_tab_and_draft(self):
        window, first = self.window, self.panel
        first.revision.setText('preserve-on-error')
        first.plan = integrated(self.root)
        with patch('build_manager.app.ProjectBridge', side_effect=ValueError('Project unavailable')):
            first.projects.setCurrentIndex(first.projects.findData('two'))
        self.assertIs(window.panel, first)
        self.assertEqual(first.project_key, 'one')
        self.assertEqual(first.projects.currentData(), 'one')
        self.assertEqual(first.revision.text(), 'preserve-on-error')
        self.assertIsNotNone(first.plan)
        self.assertIn('Project unavailable', first.status.text())

    def test_refreshing_registry_does_not_replace_other_tabs(self):
        first = self.panel
        second = self.window.run_workspace.request_new_view()
        second.projects.setCurrentIndex(second.projects.findData('two'))
        second = self.window.panel
        first.revision.setText('first-draft')
        second.revision.setText('second-draft')
        self.window.refresh()
        self.assertEqual(first.revision.text(), 'first-draft')
        self.assertEqual(second.revision.text(), 'second-draft')
        self.assertEqual((first.project_key, second.project_key), ('one', 'two'))

    def test_saved_settings_invalidate_only_tabs_for_the_same_project(self):
        window, first = self.window, self.panel
        same = window.run_workspace.request_new_view()
        other = window.run_workspace.request_new_view()
        other.projects.setCurrentIndex(other.projects.findData('two'))
        other = window.panel
        same.plan = integrated(self.root)
        other.plan = integrated(self.root)
        expected = other.plan
        window.project_settings_saved(first)
        self.assertIsNone(same.plan)
        self.assertIs(other.plan, expected)
        self.assertIn('Project settings saved', first.status.text())

    def test_empty_tab_after_registration_removal_does_not_change_siblings(self):
        window, first = self.window, self.panel
        second = window.run_workspace.request_new_view()
        second.projects.setCurrentIndex(second.projects.findData('two'))
        second = window.panel
        dock = next(dock for dock in window.run_workspace.docks if dock.widget() is second)
        first.revision.setText('keep-existing-project')
        self.data['projects'].pop('two')
        self.data['selected'] = 'one'
        window.refresh(view=second, selected=None)
        self.assertIsNone(dock.widget().project)
        self.assertIsNone(dock.widget().project_key)
        self.assertFalse(dock.widget().project_settings.isEnabled())
        self.assertEqual(first.project_key, 'one')
        self.assertEqual(first.revision.text(), 'keep-existing-project')
        dock.widget().projects.setCurrentIndex(0)
        self.assertEqual(dock.widget().project_key, 'one')
        self.assertEqual(len(window.run_workspace.docks), 2)

    def test_unavailable_initial_project_still_opens_tab_scoped_recovery_controls(self):
        from build_manager.app import ManagerWindow
        with patch('build_manager.app.ProjectBridge', side_effect=ValueError('Checkout unavailable')):
            failed = ManagerWindow(self.window.registry)
        self.addCleanup(failed.close)
        self.assertIsNone(failed.panel)
        self.assertEqual(failed.current_view.project_key, 'one')
        self.assertTrue(failed.current_view.isAncestorOf(failed.projects))
        self.assertIn('Checkout unavailable', failed.setup_summary.text())
        self.assertFalse(failed.project_settings.isEnabled())
        self.assertTrue(failed.menu_actions['Locate moved checkout…'].isEnabled())
