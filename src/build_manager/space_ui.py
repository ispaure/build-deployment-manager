# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Disk space for one project as rings or blocks, reusing the commonUtils storage charts."""
from queue import Empty, Queue
from threading import Event

from PySide6.QtCore import QRunnable, QThreadPool, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QToolButton,
                               QSplitter, QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from commonUtils.filesystem import format_size
from commonUtils.ui.file_browser.storage import Treemap
from commonUtils.ui.file_browser.storage_view import RadialMap

from .project_space import SpaceNode, chart_data, project_space

BYTES = Qt.ItemDataRole.UserRole + 1


class SizeItem(QTreeWidgetItem):
    """Sorts Size and Share by bytes, not by their text."""

    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else 1
        if column in (1, 2):
            return (self.data(1, BYTES) or 0) < (other.data(1, BYTES) or 0)
        return self.text(column).casefold() < other.text(column).casefold()
from .ui_components import HeadingLabel, style_button

# The last chart style chosen, for the next window in this session.
CHART_STYLE = {'value': 'rings'}


class MeasureSpace(QRunnable):
    def __init__(self, root, run_roots, outside, results):
        super().__init__()
        self.root, self.run_roots, self.outside, self.results = root, run_roots, outside, results
        self.cancelled = Event()

    def run(self):
        try:
            self.results.put(project_space(self.root, run_roots=self.run_roots, outside=self.outside,
                                           cancelled=self.cancelled.is_set))
        except Exception as error:  # shown in the window, never raised on the worker
            self.results.put(error)


class ProjectSpaceDialog(QDialog):
    """What a project occupies: its checkout, Git, saved runs, tmp and outside folders."""

    def __init__(self, name, root, *, run_roots=(), outside=(), cleanup=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Disk space · ' + name)
        self.resize(1100, 700)
        self.cleanup = cleanup
        self.trees = {}
        self.trail = []
        layout = QVBoxLayout(self)
        heading = QHBoxLayout()
        titles = QVBoxLayout()
        titles.addWidget(HeadingLabel('Disk space · ' + name))
        self.summary = QLabel('Measuring…')
        self.summary.setStyleSheet('color: palette(placeholder-text);')
        titles.addWidget(self.summary)
        heading.addLayout(titles, 1)
        self.scope = QComboBox()
        self.scope.setAccessibleName('What to show')
        # Everything by default: the checkout and what the project uses outside it.
        self.scope.addItem('Everything', 'all')
        self.scope.addItem('In the checkout', 'project')
        self.scope.addItem('Outside the checkout', 'outside')
        self.scope.currentIndexChanged.connect(lambda *_: self.show_scope())
        heading.addWidget(self.scope, alignment=Qt.AlignmentFlag.AlignTop)
        self.style_buttons = QButtonGroup(self)
        # The file browser's own Radial and Treemap view icons.
        from PySide6.QtCore import QSize
        from commonUtils.ui.appearance.icons import set_painted_icon
        from commonUtils.ui.file_browser.controls import ViewIcon
        for index, (key, label, icon, tip) in enumerate((
                ('rings', 'Radial', 5, 'Radial view · rings show nested folders'),
                ('blocks', 'Treemap', 3, 'Treemap view · blocks sized by space, one level at a time'))):
            button = QToolButton()
            set_painted_icon(button, ViewIcon, icon)
            button.setIconSize(QSize(23, 23))
            button.setAutoRaise(True)
            button.setCheckable(True)
            button.setToolTip(tip)
            button.setAccessibleName(label + ' view')
            button.setProperty('chartStyle', key)
            self.style_buttons.addButton(button, index)
            heading.addWidget(button, alignment=Qt.AlignmentFlag.AlignTop)
        self.style_buttons.buttonClicked.connect(lambda button: self.set_style(button.property('chartStyle')))
        layout.addLayout(heading)

        navigation = QHBoxLayout()
        self.up = style_button(QPushButton('↑ Up'), 'quiet')
        self.up.setToolTip('Back to the enclosing level')
        self.up.clicked.connect(self.go_up)
        self.where = QLabel()
        navigation.addWidget(self.up)
        navigation.addWidget(self.where, 1)
        layout.addLayout(navigation)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.charts = QStackedWidget()
        self.radial = RadialMap()
        self.radial.parent_requested.connect(self.go_up)
        self.treemap = Treemap()
        for chart in (self.radial, self.treemap):
            chart.activated.connect(self.open_key)
            chart.selected.connect(self.select_key)
            self.charts.addWidget(chart)
        splitter.addWidget(self.charts)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(['Item', 'Size', 'Share'])
        self.list.setAccessibleName('Space by item')
        self.list.setRootIsDecorated(False)
        # Largest first; click a heading to sort another way.
        self.list.setSortingEnabled(True)
        self.list.sortByColumn(1, Qt.SortOrder.DescendingOrder)
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.list.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.list.itemActivated.connect(lambda item: self.open_key(item.data(0, Qt.ItemDataRole.UserRole)))
        self.list.currentItemChanged.connect(self.list_selected)
        splitter.addWidget(self.list)
        splitter.setSizes([640, 420])
        layout.addWidget(splitter, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet('color: palette(placeholder-text); font-style: italic;')
        layout.addWidget(self.note)

        buttons = QHBoxLayout()
        self.reveal = QPushButton('Show in Finder')
        self.reveal.setEnabled(False)
        self.reveal.clicked.connect(self.show_in_finder)
        buttons.addWidget(self.reveal)
        buttons.addStretch()
        self.cleanup_button = QPushButton('Clean up…')
        self.cleanup_button.setToolTip('Review and remove saved runs, test results and builds for this project')
        self.cleanup_button.setVisible(cleanup is not None)
        self.cleanup_button.clicked.connect(lambda: cleanup and cleanup())
        buttons.addWidget(self.cleanup_button)
        close = QPushButton('Close')
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)

        self.set_style(CHART_STYLE['value'])
        self.results = Queue()
        self.job = MeasureSpace(root, tuple(run_roots), tuple(outside), self.results)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.collect)
        self.timer.start()
        for chart in (self.radial, self.treemap):
            chart.loading = True
        QThreadPool.globalInstance().start(self.job)

    # Measuring
    def collect(self):
        try:
            value = self.results.get_nowait()
        except Empty:
            return
        self.timer.stop()
        for chart in (self.radial, self.treemap):
            chart.loading = False
        if isinstance(value, Exception):
            self.summary.setText('Could not measure this project: ' + str(value))
            return
        project, outside = value
        both = SpaceNode(project.label, project.path, project.size + outside.size, '',
                         [*project.children, *outside.children])
        self.trees = dict(all=both, project=project, outside=outside)
        # Warnings such as unowned simulators belong in the summary, not only deep in a chart.
        warnings = [child.warning for child in outside.children if child.warning]
        self.summary.setText(f'{format_size(project.size)} in the checkout'
                             + (f' · {format_size(outside.size)} outside it' if outside.size else '')
                             + ''.join(' · ' + warning for warning in warnings))
        self.show_scope()

    # Navigation
    def show_scope(self):
        node = self.trees.get(self.scope.currentData())
        if node is None:
            return
        self.items, self.nodes, self.totals, root = chart_data(node)
        self.lookup = {}

        def index(current, key):
            self.lookup[key] = current
            for child in current.children:
                index(child, child.key(key))
        index(node, root)
        self.trail = [root]
        self.show_level()

    def show_level(self):
        key = self.trail[-1]
        node = self.lookup[key]
        rows = self.nodes.get(key, [])
        self.radial.root = key
        self.radial.nodes = self.nodes
        self.radial.totals = self.totals
        self.radial.set_items(rows)
        self.treemap.set_items(rows)
        self.up.setEnabled(len(self.trail) > 1)
        self.where.setText(' › '.join(self.lookup[step].label for step in self.trail))
        self.list.setSortingEnabled(False)
        self.list.clear()
        for child_key, size in rows:
            child = self.lookup[child_key]
            share = f'{size / node.size:.0%}' if node.size else ''
            item = SizeItem([child.label, format_size(size), share])
            item.setData(0, Qt.ItemDataRole.UserRole, child_key)
            item.setData(1, BYTES, size)
            item.setToolTip(0, '\n'.join(part for part in (child.path, child.note) if part))
            item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            item.setTextAlignment(2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.list.addTopLevelItem(item)
        self.list.setSortingEnabled(True)
        self.note.setText(node.note or ('Shared simulators and emulators are counted once for this Mac, not per project.'
                                        if self.scope.currentData() in ('all', 'outside') and len(self.trail) == 1 else
                                        'Double-click an item to look inside it.'))
        self.reveal.setEnabled(False)

    def open_key(self, key):
        if key in self.nodes:
            self.trail.append(key)
            self.show_level()
            self.radial.animate_navigation(1)

    def go_up(self):
        if len(self.trail) > 1:
            self.trail.pop()
            self.show_level()
            self.radial.animate_navigation(-1)

    def select_key(self, key):
        for chart in (self.radial, self.treemap):
            chart.selected_path = key
            chart.update()
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            if item.data(0, Qt.ItemDataRole.UserRole) == key:
                self.list.setCurrentItem(item)

    def list_selected(self, item, *_):
        node = self.lookup.get(item.data(0, Qt.ItemDataRole.UserRole)) if item else None
        self.reveal.setEnabled(bool(node and node.path))
        if node is not None and node.note:
            self.note.setText(node.note)
        if item is not None:
            for chart in (self.radial, self.treemap):
                chart.selected_path = item.data(0, Qt.ItemDataRole.UserRole)
                chart.update()

    def show_in_finder(self):
        item = self.list.currentItem()
        node = self.lookup.get(item.data(0, Qt.ItemDataRole.UserRole)) if item else None
        if node and node.path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(node.path))

    def set_style(self, style):
        CHART_STYLE['value'] = style
        self.charts.setCurrentWidget(self.radial if style == 'rings' else self.treemap)
        for button in self.style_buttons.buttons():
            button.setChecked(button.property('chartStyle') == style)

    def done(self, result):
        self.job.cancelled.set()
        self.timer.stop()
        super().done(result)
