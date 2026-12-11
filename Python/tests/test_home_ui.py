# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Home page summaries are computed from saved run records only."""
import unittest
from datetime import datetime, timedelta, timezone

from build_manager.home_ui import ago, last_run_text, success_rate


class HomeSummaryTests(unittest.TestCase):
    def test_relative_times_last_run_and_success_rate(self):
        now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
        self.assertEqual(ago((now - timedelta(hours=3)).isoformat(), now), '3 h ago')
        self.assertEqual(ago((now - timedelta(seconds=20)).isoformat(), now), 'just now')
        self.assertEqual(ago('not a time', now), '')
        self.assertEqual(last_run_text(None), 'Reading saved runs…')
        self.assertEqual(last_run_text([]), 'No saved runs yet')
        self.assertTrue(last_run_text([dict(status='failed', operation='Build', started_at='')])
                        .startswith('Last run: Failed · Build'))
        rows = [dict(status='passed', started_at=(now - timedelta(days=1)).isoformat()),
                dict(status='failed', started_at=(now - timedelta(days=2)).isoformat()),
                dict(status='passed', started_at=(now - timedelta(days=40)).isoformat()),
                dict(status='unreadable')]
        self.assertEqual(success_rate(rows, now=now), (2, 1))


class HistoryPresetTests(unittest.TestCase):
    def test_runs_are_filtered_by_recorded_preset(self):
        import json
        import tempfile
        from pathlib import Path
        from PySide6.QtWidgets import QApplication
        from build_manager.history import recent_runs
        from build_manager.history_ui import RunHistoryView
        QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for name, preset in (('a', 'Nightly'), ('b', None), ('c', 'Release')):
                (root / name).mkdir()
                report = dict(schema=1, status='passed', phases=[], operation='Build')
                if preset:
                    report['preset'] = preset
                (root / name / 'result.json').write_text(json.dumps(report))
            rows = recent_runs(root)
            self.assertEqual(sorted(row['preset'] for row in rows), ['', 'Nightly', 'Release'])
            view = RunHistoryView()
            view.set_rows(rows)
            self.assertEqual([view.preset_filter.itemText(i) for i in range(view.preset_filter.count())],
                             ['All presets', 'Nightly', 'Release', 'Custom or not recorded'])
            def shown():
                return sorted(view.tree.topLevelItem(i).text(5) for i in range(view.tree.topLevelItemCount())
                              if not view.tree.topLevelItem(i).isHidden())
            self.assertEqual(shown(), ['Nightly', 'Release', '—'])
            view.preset_filter.setCurrentIndex(1)
            self.assertEqual(shown(), ['Nightly'])
            view.preset_filter.setCurrentIndex(3)
            self.assertEqual(shown(), ['—'])
            # A refresh keeps the chosen preset.
            view.set_rows(rows)
            self.assertEqual(view.preset_filter.currentText(), 'Custom or not recorded')


if __name__ == '__main__':
    unittest.main()


class HistorySortTests(unittest.TestCase):
    def test_columns_sort_by_time_and_duration(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from build_manager.history_ui import RunHistoryView
        QApplication.instance() or QApplication([])
        rows = [dict(path='/r/a/result.json', status='passed', started_at='2026-12-01T10:00:00+00:00', seconds=103.7),
                dict(path='/r/b/result.json', status='failed', started_at='2026-12-03T10:00:00+00:00', seconds=9.5),
                dict(path='/r/c/result.json', status='passed', started_at='2026-12-02T10:00:00+00:00', seconds=61)]
        view = RunHistoryView()
        view.set_rows(rows)
        def order():
            return [view.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)[3] for i in range(3)]
        self.assertEqual(order(), ['b', 'c', 'a'])  # newest first
        view.tree.sortByColumn(3, Qt.SortOrder.AscendingOrder)
        self.assertEqual(order(), ['b', 'c', 'a'])  # 9.5 s, 61 s, 103.7 s
        view.tree.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        self.assertEqual(order(), ['a', 'c', 'b'])
        view.set_rows(rows)  # a refresh keeps the chosen sort
        self.assertEqual(order(), ['a', 'c', 'b'])


class RunTitleAndPresetNameTests(unittest.TestCase):
    def test_title_names_project_and_preset_and_names_reject_ampersands(self):
        from build_manager.app import run_title
        from build_manager.registry import validate_preset_name
        self.assertEqual(run_title('Logistics', 'Full Testing, Release and Build'),
                         'Logistics (Full Testing, Release and Build)')
        self.assertEqual(run_title('Logistics', None), 'Logistics (Custom run)')
        validate_preset_name('Release and Build')
        for name in ('Release & Build', '', ' ', 'x' * 101):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_preset_name(name)


class AlternateRowTests(unittest.TestCase):
    def test_stripes_follow_the_current_scheme(self):
        from PySide6.QtGui import QColor, QPalette
        from build_manager.manager_style import alternate_rows
        palette = QPalette()
        for base, text in (('#1e1e1e', '#ffffff'), ('#ffffff', '#000000')):
            palette.setColor(QPalette.ColorRole.Base, QColor(base))
            palette.setColor(QPalette.ColorRole.Text, QColor(text))
            # A stale light stripe from the previous scheme does not matter.
            palette.setColor(QPalette.ColorRole.AlternateBase, QColor('#9a9a9a'))
            stripe = alternate_rows(palette)
            self.assertLess(abs(stripe.lightnessF() - QColor(base).lightnessF()), 0.08, base)
            self.assertNotEqual(stripe, QColor(base))
