# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Searchable retained-run inventory; opening and continuation stay with the panel."""
from datetime import datetime
from pathlib import PurePath
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit,
    QStyle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QHeaderView)
from .delivery_steps import PARTIAL, shown
from .workflow_presentation import format_elapsed_time
from .ui_components import search_shortcut


SORT_KEY = Qt.ItemDataRole.UserRole + 3
RETIRED = Qt.ItemDataRole.UserRole + 4


class RunItem(QTreeWidgetItem):
    """Sorts by a stored key per column (start time, seconds), else by text."""

    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else 0
        mine, theirs = self.data(column, SORT_KEY), other.data(column, SORT_KEY)
        if mine is not None and theirs is not None and type(mine) is type(theirs):
            return mine < theirs
        return self.text(column).casefold() < other.text(column).casefold()


class RunHistoryView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('Find a saved run…')
        self.search.setAccessibleName('Search saved runs')
        self.search.setClearButtonEnabled(True)
        self.find = search_shortcut(self, self.search)
        self.filter = QComboBox()
        self.filter.setAccessibleName('Saved run status filter')
        for label, key in [('All runs', 'all'), ('Needs attention', 'attention'), ('Successful', 'completed')]:
            self.filter.addItem(label, key)
        self.preset_filter = QComboBox()
        self.preset_filter.setAccessibleName('Saved run preset filter')
        self.preset_filter.addItem('All presets', None)
        controls.addWidget(self.search, 1)
        controls.addWidget(self.preset_filter)
        controls.addWidget(self.filter)
        layout.addLayout(controls)
        self.hint = QLabel('Loading saved runs…')
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['Started', 'Operation', 'Outcome', 'Active time', 'Next step', 'Preset'])
        self.tree.setAccessibleName('Project run history')
        self.tree.setColumnWidth(0, 200)
        self.tree.setColumnWidth(1, 200)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setAlternatingRowColors(True)
        # Click a column heading to sort; newest first by default.
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        layout.addWidget(self.tree, 1)
        self.search.textChanged.connect(self.apply_filter)
        self.filter.currentIndexChanged.connect(self.apply_filter)
        self.preset_filter.currentIndexChanged.connect(self.apply_filter)

    def set_rows(self, rows):
        current = self.tree.currentItem()
        path = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        sorting = self.tree.isSortingEnabled()
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        # Completed*: the build and its checks passed, a delivery did not (delivery_steps.display).
        labels = {'passed': 'Completed', PARTIAL: 'Completed*', 'awaiting_review': 'Needs approval',
            'unknown': 'Unknown outcome', 'failed': 'Failed', 'cancelled': 'Cancelled', 'running': 'Recorded running', 'queued': 'Not started'}
        actions = {'passed': 'View results', PARTIAL: 'Finish delivery', 'awaiting_review': 'Review delivery',
            'unknown': 'Check provider', 'failed': 'Inspect failure', 'cancelled': 'Inspect interruption'}
        for row in rows:
            started = row.get('started_at', '')
            try:
                started = datetime.fromisoformat(started).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')
            except ValueError:
                pass
            state = shown(row)
            # A retired run is closed: it no longer waits for anyone, whatever it stopped at.
            outcome = (('Retired' if state == 'awaiting_review' else 'Retired · ' + labels.get(state, state))
                       if row.get('retired') else labels.get(state, state))
            item = RunItem([started or PurePath(row['path']).parent.name, row.get('operation', ''),
                outcome, format_elapsed_time(row.get('seconds')),
                'View retained evidence' if row.get('retired') else actions.get(state, 'Inspect record'),
                row.get('preset') or '—'])
            item.setData(0, Qt.ItemDataRole.UserRole + 2, row.get('preset') or '')
            item.setToolTip(5, row.get('preset') or 'Custom run, or saved before runs recorded their preset')
            item.setData(0, Qt.ItemDataRole.UserRole, row['path'])
            item.setData(0, SORT_KEY, row.get('started_at') or '')
            seconds = row.get('seconds')
            item.setData(3, SORT_KEY, float(seconds) if isinstance(seconds, (int, float)) else -1.0)
            item.setData(0, Qt.ItemDataRole.UserRole + 1, state)
            item.setData(0, RETIRED, bool(row.get('retired')))
            item.setToolTip(0, row['path'])
            item.setToolTip(1, row.get('operation', ''))
            item.setToolTip(2, ' · '.join(part for part in (labels.get(state, state), row.get('display_note')) if part))
            icon = (QStyle.StandardPixmap.SP_DialogApplyButton if state in {'passed', PARTIAL} else
                QStyle.StandardPixmap.SP_MessageBoxCritical if state in {'failed', 'unknown', 'unreadable'}
                else QStyle.StandardPixmap.SP_MessageBoxWarning)
            item.setIcon(2, self.style().standardIcon(icon))
            self.tree.addTopLevelItem(item)
            if row['path'] == path:
                self.tree.setCurrentItem(item)
        self.tree.setSortingEnabled(sorting)
        # Presets seen in these runs; "Custom or not recorded" covers older records too.
        chosen = self.preset_filter.currentData()
        self.preset_filter.blockSignals(True)
        self.preset_filter.clear()
        self.preset_filter.addItem('All presets', None)
        for name in sorted({row.get('preset') for row in rows if row.get('preset')}, key=str.casefold):
            self.preset_filter.addItem(name, name)
        self.preset_filter.addItem('Custom or not recorded', '')
        index = self.preset_filter.findData(chosen)
        self.preset_filter.setCurrentIndex(index if chosen is not None and index >= 0 else 0)
        self.preset_filter.blockSignals(False)
        self.apply_filter()

    def apply_filter(self):
        query = self.search.text().strip().casefold()
        choice = self.filter.currentData()
        visible = 0
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            state = item.data(0, Qt.ItemDataRole.UserRole + 1)
            passed = state in {'passed', PARTIAL}
            text = ' '.join(item.text(column) for column in range(item.columnCount())) + ' ' + item.toolTip(0)
            # Completed* is a success that still has a delivery to finish, so it is in both.
            attention = (not item.data(0, RETIRED) and
                         state in {PARTIAL, 'awaiting_review', 'unknown', 'failed', 'error', 'cancelled', 'interrupted',
                                   'timeout', 'unreadable'})
            matches_status = choice == 'all' or (passed if choice == 'completed' else attention)
            preset = self.preset_filter.currentData()
            matches_preset = preset is None or item.data(0, Qt.ItemDataRole.UserRole + 2) == preset
            match = query in text.casefold() and matches_status and matches_preset
            item.setHidden(not match)
            visible += bool(match)
            if not match and item is self.tree.currentItem():
                self.tree.setCurrentItem(None)
        total = self.tree.topLevelItemCount()
        self.hint.setText(f'{visible} of {total} saved runs' if visible else
            'No matching runs' if total else 'No saved runs yet')
