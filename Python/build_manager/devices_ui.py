# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Devices: the shared test devices, what each project last installed on them and
whether each one can be reached now. Reading never changes a device."""
from collections import Counter
from datetime import datetime
from queue import Empty, Queue
from threading import Event

from PySide6.QtCore import QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .home_ui import DOT_COLOURS, ago, dot
from .ui_components import HeadingLabel, style_button

SORT_ROLE = Qt.ItemDataRole.UserRole + 1
REACHABLE_COLOURS = {True: DOT_COLOURS['passed'], False: DOT_COLOURS[None], None: DOT_COLOURS['awaiting_review']}
BUILD_STATES = {
    'source_differs': (0, 'Source differs', DOT_COLOURS['awaiting_review']),
    'source_unknown': (1, 'Source unknown', DOT_COLOURS[None]),
    'same_source': (2, 'Same source', DOT_COLOURS['passed']),
    'latest': (3, 'Latest recorded', DOT_COLOURS['passed']),
    'on_device': (4, 'On device', DOT_COLOURS[None]),
}


def local_time(moment):
    try:
        return datetime.fromisoformat(str(moment).replace('Z', '+00:00')).astimezone().strftime('%Y-%m-%d %H:%M')
    except ValueError:
        return ''


def version_text(row):
    if row.get('version') and row.get('build') and row['build'] != row['version']:
        return f"{row['version']} ({row['build']})"
    return row.get('version') or row.get('build') or '—'


def build_summary(counts):
    differences, unknown = counts['source_differs'], counts['source_unknown']
    notes = []
    if differences:
        notes.append('1 differs' if differences == 1 else f'{differences} differ')
    if unknown:
        notes.append(f'{unknown} unknown')
    if notes:
        return ' · '.join(notes)
    for status in ('on_device', 'same_source', 'latest'):
        if counts[status]:
            return BUILD_STATES[status][1]
    return 'No installs'


class ReadInstalls(QRunnable):
    """Reads saved runs for install records; no adapter runs and no device is touched."""

    def __init__(self, registry, results):
        super().__init__()
        self.registry, self.results = registry, results
        self.cancelled = Event()

    def run(self):
        from .device_inventory import catalog_devices, install_history
        try:
            devices = catalog_devices(self.registry.directory)
        except Exception as error:  # an unreadable catalog is shown, never raised
            self.results.put(('devices', [], str(error)))
            return
        self.results.put(('devices', devices, ''))
        try:
            self.results.put(('installs', install_history(self.registry, self.cancelled.is_set), ''))
        except Exception as error:
            self.results.put(('installs', [], str(error)))


class ReadStatuses(QRunnable):
    """Asks Xcode, adb and the local network whether each device is reachable."""

    def __init__(self, devices, results):
        super().__init__()
        self.devices, self.results = devices, results

    def run(self):
        from .device_inventory import device_statuses
        try:
            self.results.put(('statuses', device_statuses(self.devices), ''))
        except Exception as error:
            self.results.put(('statuses', {}, str(error)))


class ReadApps(QRunnable):
    """Inspect the selected Apple device without launching or modifying any app."""

    def __init__(self, registry, device, recorded, results):
        super().__init__()
        self.registry, self.device, self.recorded, self.results = registry, device, recorded, results

    def run(self):
        from .device_inventory import apple_apps, project_app_ids
        identity = self.device['id']
        try:
            identities = project_app_ids(self.registry, self.device['platform'])
            for row in self.recorded:
                identities.setdefault(row['app'], row['project'])
            self.results.put(('apps', (identity, apple_apps(identity, identities)), ''))
        except Exception:
            self.results.put(('apps', (identity, None), 'Live app inventory is unavailable for this device.'))


class SortedItem(QTreeWidgetItem):
    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else 0
        mine, theirs = self.data(column, SORT_ROLE), other.data(column, SORT_ROLE)
        if mine is None or theirs is None or mine == theirs:
            return self.text(0).casefold() < other.text(0).casefold()
        return mine < theirs


def table(headers, accessible):
    view = QTreeWidget()
    view.setColumnCount(len(headers))
    view.setHeaderLabels(headers)
    view.setAccessibleName(accessible)
    view.setRootIsDecorated(False)
    view.setUniformRowHeights(True)
    view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    view.setStyleSheet('QTreeWidget::item { padding: 4px 2px; }')
    header = view.header()
    header.setStretchLastSection(False)
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for column in range(1, len(headers)):
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
    view.setSortingEnabled(True)
    return view


class DevicesView(QWidget):
    """Left: the test devices from Manager settings. Right: the selected device's builds and connection."""
    settings_requested = Signal()

    def __init__(self, registry, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.devices, self.installs, self.statuses = [], [], {}
        self.observed, self.reading_apps, self.app_errors = {}, set(), {}
        self.error, self.status_error = '', ''
        self.loading = self.checking = False
        self.job = None
        self.results = Queue()
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.collect)
        # Reachability changes as devices sleep or leave the network: check again while shown.
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(30000)
        self.status_timer.timeout.connect(self.check_statuses)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(5)
        self.splitter = splitter
        layout.addWidget(splitter, 1)

        left = QWidget()
        side = QVBoxLayout(left)
        side.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.addWidget(HeadingLabel('Test devices', section=True), 1)
        self.refresh_button = style_button(QPushButton('Refresh'), 'quiet')
        self.refresh_button.setToolTip('Read install records again and check which devices can be reached')
        self.refresh_button.clicked.connect(self.refresh)
        top.addWidget(self.refresh_button)
        side.addLayout(top)
        self.list = table(['Device', 'Build status', 'Reachable'], 'Test devices')
        comparison = 'Compared with the latest recorded install of each app on the same platform.'
        self.list.headerItem().setToolTip(1, comparison)
        self.list.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.list.setSortingEnabled(False)  # catalog order (iOS, then Android) until a header is clicked
        self.list.header().sectionClicked.connect(lambda *_: self.list.setSortingEnabled(True))
        self.list.currentItemChanged.connect(self.select_device)
        side.addWidget(self.list, 1)
        self.hint = QLabel('Add or rename devices in Manager settings › Devices.')
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet('color: palette(placeholder-text);')
        side.addWidget(self.hint)
        self.manage_button = style_button(QPushButton('Manage devices…'), 'quiet')
        self.manage_button.setToolTip('Add, rename or remove test devices, and choose which open the app after an install')
        self.manage_button.clicked.connect(self.settings_requested)
        side.addWidget(self.manage_button, alignment=Qt.AlignmentFlag.AlignLeft)
        splitter.addWidget(left)

        right = QWidget()
        body = QVBoxLayout(right)
        body.setContentsMargins(0, 0, 0, 0)
        self.title = HeadingLabel('')
        self.subtitle = QLabel()
        self.subtitle.setStyleSheet('color: palette(placeholder-text);')
        body.addWidget(self.title)
        body.addWidget(self.subtitle)
        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.problem.setStyleSheet('color: palette(link);')
        self.problem.hide()
        body.addWidget(self.problem)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.fields = {}
        for name in ('Connection', 'IP address', 'Network name', 'Model', 'System', 'Last seen by Xcode',
                     'After install', 'Device ID'):
            label = QLabel()
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setWordWrap(True)
            self.fields[name] = label
            form.addRow(name, label)
        body.addLayout(form)
        body.addSpacing(8)
        body.addWidget(HeadingLabel('Builds on this device', section=True))
        self.builds = table(['Project', 'Version', 'Built', 'Status', 'Installed', 'Install source'], 'Builds on this device')
        self.builds.headerItem().setToolTip(2, 'When the installed package was built, from the Manager’s saved build records.')
        self.builds.headerItem().setToolTip(3, comparison)
        self.builds.headerItem().setToolTip(4, 'When this version was installed on the selected device.')
        self.builds.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        body.addWidget(self.builds, 1)
        self.empty = QLabel()
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet('color: palette(placeholder-text);')
        body.addWidget(self.empty)
        splitter.addWidget(right)
        splitter.setSizes([380, 820])
        self.dots = {}

    # Loading ------------------------------------------------------------------

    def icon(self, colour):
        if colour not in self.dots:
            self.dots[colour] = dot(colour)
        return self.dots[colour]

    def refresh(self):
        if self.job is not None:
            self.job.cancelled.set()
        self.loading = True
        self.observed.clear()
        self.app_errors.clear()
        self.job = ReadInstalls(self.registry, self.results)
        QThreadPool.globalInstance().start(self.job)
        self.timer.start()
        self.update_list()

    def check_statuses(self):
        if self.checking or not self.devices:
            return
        self.checking = True
        QThreadPool.globalInstance().start(ReadStatuses(list(self.devices), self.results))
        self.timer.start()

    def collect(self):
        try:
            while True:
                kind, value, error = self.results.get_nowait()
                if kind == 'devices':
                    self.devices, self.error = value, error
                    self.checking = False
                    self.check_statuses()
                elif kind == 'installs':
                    self.installs, self.loading = value, False
                    self.error = self.error or error
                elif kind == 'statuses':
                    self.statuses, self.status_error, self.checking = value, error, False
                elif kind == 'apps':
                    identity, observed = value
                    self.reading_apps.discard(identity)
                    self.observed[identity] = observed
                    self.app_errors[identity] = error
                self.update_list()
                self.check_apps()
        except Empty:
            pass
        if not self.loading and not self.checking and not self.reading_apps:
            self.timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        if self.job is None:
            self.refresh()
        else:
            self.check_statuses()
        self.status_timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.status_timer.stop()

    def stop(self):
        self.status_timer.stop()
        self.timer.stop()
        if self.job is not None:
            self.job.cancelled.set()

    # Showing ------------------------------------------------------------------

    def labels(self):
        return {row['id']: row['label'] for row in self.devices}

    def device_builds(self, device):
        from .device_inventory import device_builds, live_device_builds
        row = next((row for row in self.devices if row['id'] == device), None)
        return live_device_builds(device_builds(self.installs, device), self.observed.get(device),
                                  row['platform'] if row else '')

    def select_device(self, *_):
        self.show_device()
        if self.isVisible():
            self.check_apps()

    def check_apps(self):
        from .device_inventory import APPLE_SYSTEMS, device_builds
        identity = self.current_id()
        row = next((row for row in self.devices if row['id'] == identity), None)
        if (not self.isVisible() or self.loading or row is None or row['platform'] not in APPLE_SYSTEMS
                or identity in self.observed or identity in self.reading_apps):
            return
        self.reading_apps.add(identity)
        QThreadPool.globalInstance().start(ReadApps(self.registry, row, device_builds(self.installs, identity),
                                                     self.results))
        self.timer.start()

    def current_id(self):
        item = self.list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def update_list(self):
        selected = self.current_id()
        self.list.blockSignals(True)
        self.list.clear()
        from .device_inventory import PLATFORM_LABELS
        for order, row in enumerate(self.devices):
            item = SortedItem([row['label'], '', ''])
            item.setData(0, Qt.ItemDataRole.UserRole, row['id'])
            item.setData(0, SORT_ROLE, order)
            item.setToolTip(0, f"{PLATFORM_LABELS[row['platform']]} · {row['id']}")
            if self.loading:
                item.setText(1, 'Reading…')
            else:
                counts = Counter(build['build_status'] for build in self.device_builds(row['id']))
                item.setText(1, build_summary(counts))
                item.setData(1, SORT_ROLE, (-counts['source_differs'], -counts['source_unknown']))
                if counts['source_differs']:
                    item.setIcon(1, self.icon(DOT_COLOURS['awaiting_review']))
            status = self.statuses.get(row['id'])
            if status is None:
                item.setText(2, 'Checking…' if self.checking else '')
            else:
                reachable = status.get('reachable')
                item.setText(2, 'Yes' if reachable else 'No' if reachable is False else 'Unknown')
                item.setIcon(2, self.icon(REACHABLE_COLOURS[reachable]))
                item.setToolTip(2, status.get('connection', ''))
                item.setData(2, SORT_ROLE, {True: 0, None: 1, False: 2}[reachable])
            self.list.addTopLevelItem(item)
        current = next((self.list.topLevelItem(index) for index in range(self.list.topLevelItemCount())
                        if self.list.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole) == selected),
                       self.list.topLevelItem(0))
        self.list.setCurrentItem(current)
        self.list.blockSignals(False)
        hint = 'The list comes from Manager settings › Devices.'
        if self.error and not self.devices:
            hint = 'The device list could not be read: ' + self.error + '\n' + hint
        elif not self.devices and not self.loading:
            hint = 'No test devices yet. ' + hint
        self.hint.setText(hint)
        self.show_device()

    def show_device(self, *_):
        device = next((row for row in self.devices if row['id'] == self.current_id()), None)
        if device is None:
            self.title.setText('No device selected')
            self.subtitle.clear()
            for label in self.fields.values():
                label.clear()
            self.builds.clear()
            self.empty.setText('')
            return
        from .device_inventory import PLATFORM_LABELS
        status = self.statuses.get(device['id']) or {}
        self.title.setText(device['label'])
        name = status.get('name')
        self.subtitle.setText(PLATFORM_LABELS[device['platform']] + (f' · calls itself “{name}”'
                                                                     if name and name != device['label'] else ''))
        problem = status.get('detail') if status.get('reachable') is None else ''
        problem = problem or self.status_error
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem))
        checking = 'Checking…' if self.checking and not status else ''
        self.fields['Connection'].setText(status.get('connection') or checking or '—')
        self.fields['IP address'].setText(', '.join(status.get('addresses') or []) or checking or
                                          ('Not found on the local network' if status else '—'))
        self.fields['Network name'].setText(status.get('hostname') or '—')
        self.fields['Model'].setText(status.get('model') or '—')
        self.fields['System'].setText(status.get('os') or '—')
        seen = status.get('last_seen')
        self.fields['Last seen by Xcode'].setText(f'{local_time(seen)} ({ago(seen)})' if seen else '—')
        self.fields['After install'].setText('Opens the app' if device['opens'] else 'Leaves the app closed')
        self.fields['Device ID'].setText(device['id'])
        self.builds.setSortingEnabled(False)
        self.builds.clear()
        builds = [] if self.loading else self.device_builds(device['id'])
        labels = self.labels()
        for row in builds:
            state = row['build_status']
            rank, text, colour = BUILD_STATES[state]
            built_at, installed_at = row.get('built_at', ''), row['installed_at']
            item = SortedItem([row['project'], version_text(row), ago(built_at) or '—', text,
                               ago(installed_at) or '—', row.get('source', 'Unknown')])
            item.setData(2, SORT_ROLE, built_at)
            item.setData(3, SORT_ROLE, rank)
            item.setData(4, SORT_ROLE, installed_at)
            item.setIcon(3, self.icon(colour))
            item.setToolTip(0, row['app'])
            item.setToolTip(2, local_time(built_at) or 'Build time is unavailable in the saved records.')
            if installed_at:
                item.setToolTip(4, local_time(installed_at) + (' · ' + row['operation'] if row['operation'] else ''))
            details = [f"Installed here: {version_text(row)}"]
            if row['sha256']:
                details[0] += f", package {row['sha256'][:12]}"
            if newer := row.get('newer'):
                where = labels.get(newer['device'], newer['device'])
                detail = f"Latest recorded: {version_text(newer)} on {where}, {local_time(newer['installed_at'])}"
                if newer['sha256']:
                    detail += f", package {newer['sha256'][:12]}"
                details.append(detail)
                details.append({
                    'same_source': 'Both builds captured the same source files.',
                    'source_differs': 'The captured source files differ.',
                    'source_unknown': 'Saved records do not have enough source information to compare these builds.',
                }[state])
            item.setToolTip(3, '\n'.join(details))
            self.builds.addTopLevelItem(item)
        self.builds.setSortingEnabled(True)
        if self.loading:
            self.empty.setText('Reading install records from every project’s saved runs…')
        elif device['id'] in self.reading_apps:
            self.empty.setText('Reading installed apps from the device…')
        elif error := self.app_errors.get(device['id']):
            self.empty.setText(error + ' Showing the Manager’s install records.')
        elif not builds:
            self.empty.setText('No registered project apps found on this device.' if device['id'] in self.observed
                               else 'No install on this device is recorded in any project’s saved runs.')
        else:
            self.empty.clear()
