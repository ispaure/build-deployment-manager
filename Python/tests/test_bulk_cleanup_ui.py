# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The Bulk clean up button sits beside Manager settings; analysis totals feed one cleanup button."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from build_manager.app import ManagerWindow
from build_manager.bulk_cleanup import HELD, RECENT, ProjectAnalysis, SimulatorUsage
from build_manager.bulk_cleanup_ui import BulkCleanupDialog, BulkCleanupProgressDialog
from build_manager.registry import Registry

MB = 1024 * 1024
CACHE, BUILD = {'path': '/one/cache', 'allocated_bytes': 30 * MB}, {'path': '/two/build', 'allocated_bytes': 20 * MB}
RUN = {'path': '/two/runs/a', 'source': 'evidence', 'allocated_bytes': 12 * MB, 'action': {'bulky_bytes': 10 * MB}}
ANALYSES = [ProjectAnalysis('one', 'One', '/one', 100 * MB, 30 * MB, 30 * MB, (CACHE,), (CACHE,),
                            kept=((RECENT, 40 * MB),), kept_rows=(('/one/recent', 'Recently written', 40 * MB),)),
            ProjectAnalysis('two', 'Two', '/two', 50 * MB, 0, 20 * MB, (), (BUILD,),
                            evidence_bytes=10 * MB, evidence_rows=(RUN,),
                            kept=((HELD, 5 * MB),), kept_rows=(('/two/runs/b', 'Run is active', 5 * MB),)),
            ProjectAnalysis('three', 'Three', '/three', error='Checkout is missing')]


GB = 1024 ** 3
SIMULATORS = (SimulatorUsage('A', 'iPhone 17e', 'iOS 26.5', 'xcode-default', size=77 * GB, dead_bytes=62 * GB,
                             apps=(('Portal2', 12 * GB), ('Delta', GB // 3))),
              SimulatorUsage('B', 'P2 iPad', 'iOS 26.5', 'recorded', 'Portal 2', 'p2', size=14 * GB,
                             apps=(('Portal2', 12 * GB),)),
              SimulatorUsage('C', 'Scratch', 'iOS 27.3', 'unowned', size=2 * GB),
              SimulatorUsage('D', 'iPad (A16)', 'iOS 27.3', 'xcode-default', size=GB // 50))


def simulators(*, cancelled, report):
    report(1, 4, 'Measuring simulator iPhone 17e…')
    return SIMULATORS


class Projects:
    def read(self):
        return dict(projects={item.key: dict(name=item.name, root=item.root) for item in ANALYSES})


def analyze(_registry, *, cancelled, report, publish, step):
    for index, item in enumerate(ANALYSES):
        report(index, len(ANALYSES), item.name + ' · Checking file metadata · /deep/folder/435f9885t0.jpg')
        step(120, 0, 'Checking file metadata · /deep/folder/435f9885t0.jpg')
        publish(item)
    return list(ANALYSES)


class BulkCleanupUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait(self, condition, timeout=5):
        end = monotonic() + timeout
        while not condition() and monotonic() < end:
            self.app.processEvents()
        self.assertTrue(condition())

    def test_button_sits_beside_manager_settings_and_opens_one_window(self):
        with TemporaryDirectory() as directory:
            window = ManagerWindow(Registry(Path(directory)))
            try:
                bar = window.manager_bar.layout()
                index = bar.indexOf(window.bulk_cleanup_button)
                self.assertEqual(bar.itemAt(index + 1).widget(), window.manager_settings_button)
                with patch('build_manager.bulk_cleanup.analyze_all', side_effect=analyze), \
                        patch('build_manager.bulk_cleanup.analyze_simulators', side_effect=simulators):
                    first = window.open_bulk_cleanup()
                    self.assertIs(window.open_bulk_cleanup(), first)
                    self.assertFalse(first.isModal())
                    self.wait(lambda: first.job is None)
                first.close()
                self.wait(lambda: ('bulk-cleanup',) not in window.tool_windows)
            finally:
                window.close()

    def test_analysis_shows_each_project_and_totals(self):
        dialog = BulkCleanupDialog(Projects(), analyze=analyze, simulators=simulators)
        self.addCleanup(dialog.deleteLater)
        self.wait(lambda: len(dialog.analyses) == 3 and dialog.job is None)
        self.assertTrue(dialog.include_builds.isChecked())
        self.assertTrue(dialog.include_evidence.isChecked())
        self.assertEqual([value.text() for value in dialog.totals.values],
                         ['150.0 MB', '60.0 MB', '90.0 MB', '45.0 MB'])
        one, two, three = (dialog.items[key] for key in ('one', 'two', 'three'))
        columns = range(1, 10)
        self.assertEqual([one.text(c) for c in columns],
                         ['100.0 MB', '30.0 MB', '—', '—', '30.0 MB', '40.0 MB', 'Written in the last day',
                          '70.0 MB', 'Clean up 1 location · frees up tomorrow'])
        self.assertEqual([two.text(c) for c in columns],
                         ['50.0 MB', '—', '20.0 MB', '10.0 MB', '30.0 MB', '5.0 MB', 'Needed by a saved run',
                          '20.0 MB', 'Clean up 2 locations'])
        self.assertIn('/two/build', two.toolTip(9))
        self.assertIn('/two/runs/a', two.toolTip(4))
        self.assertIn('Finish, deliver or retire', two.toolTip(7))
        self.assertIn('/two/runs/b', two.toolTip(6))
        self.assertEqual(three.text(9), 'Could not analyze')
        self.assertEqual(three.toolTip(9), 'Checkout is missing')
        self.assertEqual(dialog.clean_button.text(), 'Clean up 60.0 MB in 2 projects')
        self.assertIn('retry or delivery', dialog.explanation.text())
        self.assertIn('copied installers', dialog.explanation.text())
        self.assertIn('Largest kept reason: One, 40.0 MB written in the last day.', dialog.status.text())

        dialog.include_evidence.setChecked(False)  # without saved-run files
        self.assertEqual(two.text(4), 'Not included')
        self.assertEqual(dialog.clean_button.text(), 'Clean up 50.0 MB in 2 projects')
        self.assertNotIn('copied installers', dialog.explanation.text())

        dialog.include_builds.setChecked(False)  # caches only, without analyzing again
        self.assertEqual([value.text() for value in dialog.totals.values],
                         ['150.0 MB', '30.0 MB', '120.0 MB', '45.0 MB'])
        self.assertEqual([two.text(c) for c in range(1, 6)], ['50.0 MB', '—', 'Not included', 'Not included', 'Nothing'])
        self.assertEqual(two.text(9), 'Nothing now · review runs in History')
        self.assertEqual(dialog.clean_button.text(), 'Clean up 30.0 MB in 1 project')
        self.assertNotIn('retry or delivery', dialog.explanation.text())
        requested = []
        dialog.cleanup_requested.connect(lambda analyses, builds, evidence: requested.append((analyses, builds, evidence)))
        dialog.clean_button.click()
        self.assertEqual(requested, [(ANALYSES, False, False)])
        dialog.set_cleanup_running(True)
        self.assertFalse(dialog.clean_button.isEnabled())
        self.assertFalse(dialog.include_builds.isEnabled())
        self.assertFalse(dialog.include_evidence.isEnabled())

    def test_simulators_section_lists_owners_space_and_calls(self):
        dialog = BulkCleanupDialog(Projects(), analyze=analyze, simulators=simulators)
        self.addCleanup(dialog.deleteLater)
        self.wait(lambda: dialog.job is None and dialog.simulator_rows is not None)
        self.assertTrue(dialog.simulator_section.isVisibleTo(dialog))
        self.assertEqual(dialog.simulator_summary.text(),
                         '4 simulators use 93.0 GB: 1 recorded (14.0 GB), 2 Xcode default (77.0 GB), '
                         '1 unowned (2.0 GB). 2 need attention; see Call.')
        table = dialog.simulator_table
        rows = {table.topLevelItem(index).text(0): table.topLevelItem(index) for index in range(table.topLevelItemCount())}
        self.assertEqual(set(rows), {'iPhone 17e', 'P2 iPad', 'Scratch'})  # the small default is left out
        heavy = rows['iPhone 17e']
        self.assertEqual([heavy.text(column) for column in range(1, 6)],
                         ['iOS 26.5', 'Xcode default', '77.0 GB', '62.0 GB', 'Portal2, Delta'])
        self.assertIn('Erase it', heavy.text(6))
        self.assertEqual(rows['P2 iPad'].text(2), 'Portal 2')
        self.assertEqual(rows['P2 iPad'].text(6), '—')
        self.assertIn('Adopt', rows['Scratch'].text(6))
        self.assertEqual(table.topLevelItem(0).text(0), 'iPhone 17e')  # largest first

    def test_simulators_can_be_left_out_or_fail_without_hiding_projects(self):
        dialog = BulkCleanupDialog(Projects(), analyze=analyze, simulators=None)
        self.addCleanup(dialog.deleteLater)
        self.wait(lambda: dialog.job is None and len(dialog.analyses) == 3)
        self.assertFalse(dialog.simulator_section.isVisibleTo(dialog))

        def broken(**_options):
            raise OSError('Device set is unreadable')
        failing = BulkCleanupDialog(Projects(), analyze=analyze, simulators=broken)
        self.addCleanup(failing.deleteLater)
        self.wait(lambda: failing.job is None and len(failing.analyses) == 3)
        self.assertEqual(failing.simulator_summary.text(), 'Simulators could not be measured: Device set is unreadable')
        # Simulators have their own share of the bar, and a finished analysis fills it.
        self.assertEqual((failing.progress.bar.value(), failing.progress.bar.maximum()), (400, 400))
        self.assertEqual((dialog.progress.bar.value(), dialog.progress.bar.maximum()), (300, 300))
        self.assertIn('can be cleaned up', failing.status.text())

    def test_progress_stays_on_one_fixed_line_below_the_table(self):
        from build_manager.bulk_cleanup_ui import Job
        release = Event()

        def slow(_registry, *, cancelled, report, publish, step):
            report(0, 2, 'One · Reading project storage…')
            step(1, 4, 'Checking storage scope 2 of 4…')
            release.wait(5)
            return []
        dialog = BulkCleanupDialog(Projects(), analyze=slow, simulators=None)
        self.addCleanup(dialog.deleteLater)
        dialog.resize(700, 500)
        dialog.show()
        self.wait(lambda: dialog.job is not None and dialog.job.scope[1] == .25)
        self.wait(lambda: dialog.progress.bar.value() == 25)
        self.assertEqual(dialog.progress.bar.maximum(), 300)
        self.assertEqual(dialog.status.caption, 'One (1 of 3) · Checking storage scope 2 of 4…')
        self.assertLess(dialog.table.geometry().bottom(), dialog.progress_row.geometry().top())
        table = dialog.table.geometry()
        line = dialog.status.height()
        job = dialog.job
        for path in ('/a', '/' + 'very-long-folder-name/' * 40 + '435f9885t0.jpg'):
            job.step(9876, 0, 'Checking file metadata · ' + path)
            dialog.collect()
            self.app.processEvents()
            self.assertEqual(dialog.table.geometry(), table)
            self.assertEqual(dialog.status.height(), line)
        self.assertEqual(dialog.status.caption, 'One (1 of 3) · Checking file metadata · 9,876 files checked')
        self.assertEqual(dialog.progress.bar.maximum(), 0)  # busy: no file total is known
        self.assertEqual([dialog.items[key].text(BulkCleanupDialog.STATUS) for key in ('one', 'two', 'three')],
                         ['Analyzing…', 'Waiting…', 'Waiting…'])
        self.assertTrue(dialog.status.path.endswith('/435f9885t0.jpg'))
        self.assertEqual(dialog.status.toolTip(), dialog.status.text())  # hover shows the whole line
        shown = dialog.status.fontMetrics().elidedText(dialog.status.path, Qt.TextElideMode.ElideLeft, 200)
        self.assertTrue(shown.startswith('…') and shown.endswith('435f9885t0.jpg'), shown)
        job.step(0, 0, 'Measuring the checkout…')
        dialog.collect()
        self.assertEqual(dialog.progress.bar.maximum(), 0)  # still busy: no total while measuring
        release.set()
        self.wait(lambda: dialog.job is None)
        self.assertEqual((dialog.progress.bar.value(), dialog.progress.bar.maximum()), (300, 300))

    def test_progress_window_updates_regained_space_and_waits_to_close(self):
        release = Event()

        def clean(_registry, analyses, *, builds, evidence, cancelled, report, publish, step):
            self.assertFalse(builds)
            self.assertFalse(evidence)
            for item in analyses:
                publish(item.key, None)
                report(0, 1, 'Removing ' + item.name)
                release.wait(5)
                publish(item.key, dict(regained=25 * MB, removed=['/one/cache'], skipped=[], failed=[]))
            return {}
        dialog = BulkCleanupProgressDialog(Projects(), ANALYSES, builds=False, evidence=False, clean=clean)
        self.addCleanup(dialog.deleteLater)
        finished = []
        dialog.cleanup_finished.connect(lambda: finished.append(True))
        self.assertEqual(list(dialog.items), ['one'])
        self.wait(lambda: dialog.items['one'].text(3) == 'Cleaning…')
        self.assertFalse(dialog.close_button.isEnabled())
        dialog.reject()  # asks to stop, but never abandons the removal in progress
        self.assertTrue(dialog.close_requested)
        release.set()
        self.wait(lambda: finished)
        self.assertEqual(dialog.items['one'].text(2), '25.0 MB')
        self.assertEqual(dialog.items['one'].text(3), 'Done · 1 removed')
        self.assertEqual([value.text() for value in dialog.totals.values], ['150.0 MB', '25.0 MB', '125.0 MB'])
        self.assertIn('Regained 25.0 MB', dialog.status.text())


if __name__ == '__main__':
    unittest.main()
