# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Delivery summaries preserve partial outcomes and lead to retained evidence."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from PySide6.QtWidgets import QApplication
from build_manager.run_ui import RunView
from test_journeys import integrated


class ResultsOverviewTests(unittest.TestCase):
    @staticmethod
    def reported_case():
        return dict(name='case', classname='Fixture', suite='Unit', status='passed',
                    seconds=.2, message='')

    def test_presenter_updates_scope_and_expired_interim_totals_without_changed_final_cases(self):
        from build_manager.run_test_results_ui import TestResultsView
        presenter = TestResultsView()
        self.addCleanup(presenter.close)
        facts = {'android': dict(tests=[self.reported_case()], live_tests=[{}])}
        presenter.present(facts)
        self.assertFalse(presenter.tests.isColumnHidden(4))
        self.assertIn('interim', presenter.result_counts.text())
        facts['android']['live_tests'] = []
        presenter.present(facts)
        self.assertNotIn('interim', presenter.result_counts.text())
        presenter.present(facts, selected=True)
        self.assertTrue(presenter.tests.isColumnHidden(4))
        self.assertTrue(presenter.timings.isColumnHidden(3))
        presenter.present(facts, selected=False)
        self.assertFalse(presenter.tests.isColumnHidden(4))
        presenter.tests.setCurrentItem(presenter.tests.topLevelItem(0))
        self.assertIn('Fixture.case', presenter.test_detail.toPlainText())
        presenter.tests.setCurrentItem(None)
        self.assertEqual(presenter.test_detail.toPlainText(), '')

    def test_reset_repopulates_identical_retained_test_facts(self):
        previous = [dict(id='android', status='passed', tests=[self.reported_case()])]
        for _ in range(2):
            self.view.reset(self.plan, previous)
            self.assertEqual(self.view.tests.topLevelItemCount(), 1)
            self.assertEqual(self.view.timings.topLevelItemCount(), 1)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.plan = integrated(Path(root.name))
        self.view = RunView()
        self.addCleanup(self.view.close)
        self.view.reset(self.plan)

    def test_partial_delivery_is_explicit_and_inspectable(self):
        self.view.update_phase(dict(id='firebase', status='passed'))
        self.view.update_phase(dict(id='testflight', status='unknown'))
        self.view.complete(dict(status='unknown'))
        self.assertEqual(self.view.selected, 'testflight')
        self.assertIn('1 delivered', self.view.outcome_view.deliveries.text())
        self.assertIn('1 unknown outcome', self.view.outcome_view.deliveries.text())
        self.assertIn('provider', self.view.outcome_view.guidance.text())
        first, second = [self.view.delivered.topLevelItem(i) for i in range(2)]
        self.assertEqual(first.text(1), 'Delivered')
        self.assertFalse(first.icon(1).isNull())
        self.assertEqual(second.text(1), 'Unknown outcome')
        self.view.inspect_delivered(second)
        self.assertEqual(self.view.selected, 'testflight')
        self.assertEqual(self.view.tabs.currentWidget(), self.view.steps.parentWidget())

    def test_success_preserves_overview_and_inspected_step(self):
        self.view.complete(dict(status='passed'))
        self.assertEqual(self.view.results_workspace.flow.pages.currentIndex(), 0)
        self.view.inspect_summary_phase('android')
        self.view.complete(dict(status='passed'))
        self.assertEqual(self.view.results_workspace.flow.pages.currentIndex(), 0)
        self.assertTrue(self.view.results_workspace.flow.has_group_scope())
        self.assertEqual(self.view.selected, 'android')

    def test_prepared_files_keep_path_and_full_identity_in_evidence(self):
        retained = Path(self.plan.workspace).parent
        self.view.evidence_root = retained
        path = str(retained / 'App.zip')
        self.view.update_phase(dict(id='prepare', status='passed', artifacts=[dict(
            path=path, original_path='/workspace/ReleaseApp.zip', sha256='a'*64)]))
        item = self.view.delivered.topLevelItem(2)
        self.assertEqual(item.text(0), 'ReleaseApp.zip')
        self.assertEqual(item.text(1), 'File missing · record retained')
        # The column names the folder inside the run; the full path stays in the tooltip.
        self.assertEqual(item.text(2), 'Run folder')
        self.assertEqual(item.toolTip(2), path)
        self.view.inspect_delivered(item)
        self.assertIs(self.view.technical.navigator.currentWidget(), self.view.detail)
        self.assertIn('a'*64, self.view.detail.toPlainText())

    def test_live_updates_preserve_expansion_and_exact_selected_file(self):
        self.view.update_phase(dict(id='prepare', status='passed', artifacts=[
            dict(path='/retained/one.zip', sha256='a'*64),
            dict(path='/retained/two.zip', sha256='b'*64)]))
        self.view.delivered.topLevelItem(0).setExpanded(True)
        self.view.delivered.setCurrentItem(self.view.delivered.topLevelItem(3))
        self.view.update_phase(dict(id='firebase', status='running'))
        self.assertEqual(self.view.delivered.currentItem().text(0), 'two.zip')
        self.assertTrue(self.view.delivered.topLevelItem(0).isExpanded())
        current = self.view.delivered.currentItem()
        self.view.refresh_summary()
        self.assertIs(self.view.delivered.currentItem(), current)
