# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Devices: the shared test devices, what each project last installed on them and
whether each one can be reached now. Reading never changes a device."""
from collections import Counter
from datetime import datetime
from queue import Empty, Queue
from threading import Event

from PySide6.QtCore import QEvent, QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QSplitter, QMenu, QTabBar, QMessageBox, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .home_ui import DOT_COLOURS, ago, dot
from .ui_components import HeadingLabel, style_button

SORT_ROLE = Qt.ItemDataRole.UserRole + 1
REACHABLE_COLOURS = {True: DOT_COLOURS['passed'], False: DOT_COLOURS[None], None: DOT_COLOURS['awaiting_review']}
GRID_WORDS = {'latest': 'Latest', 'same_source': 'Latest source', 'source_differs': 'Older', 'source_unknown': 'Unknown',
              'on_device': 'On device'}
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
            installs = install_history(self.registry, self.cancelled.is_set)
            self.results.put(('installs', installs, ''))
        except Exception as error:
            self.results.put(('installs', [], str(error)))
            self.results.put(('expiries', {}, ''))
            return
        from .device_inventory import device_builds
        from .expiry import installed_expiry
        expiries = {}
        try:
            for device in devices:
                for row in device_builds(installs, device['id']):
                    if row['sha256'] not in expiries and not self.cancelled.is_set():
                        expiries[row['sha256']] = installed_expiry(row)
        except Exception:  # a missing expiry only loses its warning
            pass
        self.results.put(('expiries', expiries, ''))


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
        # Apple or Android; hidden while the list has only one of them.
        self.family = QTabBar()
        self.family.setAccessibleName('Device platform')
        self.family.setDrawBase(False)
        self.family.setExpanding(False)
        for name in ('Apple', 'Android'):
            self.family.addTab(name)
        self.family.currentChanged.connect(lambda *_: self.update_list())
        self.family.hide()
        side.addWidget(self.family)
        self.glyphs = {}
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
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setAccessibleName('Builds and transfers')
        page = QWidget()
        builds = QVBoxLayout(page)
        builds.setContentsMargins(0, 6, 0, 0)
        self.builds = table(['Project', 'Version', 'Built', 'Status', 'Installed', 'Install source'], 'Builds on this device')
        self.builds.headerItem().setToolTip(2, 'When the installed package was built, from the Manager’s saved build records.')
        self.builds.headerItem().setToolTip(3, comparison)
        self.builds.headerItem().setToolTip(4, 'When this version was installed on the selected device.')
        self.builds.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        builds.addWidget(self.builds, 1)
        self.empty = QLabel()
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet('color: palette(placeholder-text);')
        builds.addWidget(self.empty)
        self.tabs.addTab(page, 'Builds on this device')
        from .transfers_ui import InstallSignals, TransfersView
        self.transfers = TransfersView(registry, self)
        self.tabs.addTab(self.transfers, 'Transfers')
        self.tabs.setTabToolTip(1, 'Apps being sent to any device now, from here, a run or the command line')
        # Every app against every device of the chosen platform.
        self.grid = QTreeWidget()
        self.grid.setRootIsDecorated(False)
        self.grid.setAccessibleName('Which device has which build')
        self.grid.setStyleSheet('QTreeWidget::item { padding: 4px 2px; }')
        self.grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.grid_popup)
        self.grid.itemDoubleClicked.connect(self.open_cell)
        self.tabs.addTab(self.grid, 'All devices')
        self.tabs.setTabToolTip(2, 'Which device has which build of every app. Right-click a cell to send one.')
        self.tabs.currentChanged.connect(lambda *_: self.show_grid())
        self.transfers.counted.connect(self.count_transfers)
        self.transfers.settled.connect(self.refresh)
        self.transfers.retry_requested.connect(lambda device, app: self.install_latest(device, [app]))
        body.addWidget(self.tabs, 1)
        self.reading_expiries = False
        self.expiries = {}  # package SHA-256: when its signing expires
        self.sending = set()  # (device, app or None) asked for here and not finished
        self.signals = InstallSignals()
        self.signals.finished.connect(self.install_finished)
        for view, handler in ((self.list, self.device_popup), (self.builds, self.build_popup)):
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(handler)
        splitter.addWidget(right)
        splitter.setSizes([380, 820])
        self.dots = {}

    # Loading ------------------------------------------------------------------

    def icon(self, colour):
        if colour not in self.dots:
            self.dots[colour] = dot(colour)
        return self.dots[colour]

    def glyph(self, name):
        color = self.palette().text().color()
        if (name, color.rgba()) not in self.glyphs:
            from .workflow_icons import themed_icon
            self.glyphs[name, color.rgba()] = themed_icon(name, color, max(2, self.devicePixelRatioF()))
        return self.glyphs[name, color.rgba()]

    def changeEvent(self, event):
        super().changeEvent(event)
        # Glyphs take the text colour: draw them again after a light/dark switch.
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, 'dots'):
            self.update_list()

    def shown_devices(self):
        """The devices of the chosen platform tab, or all of them when there is only one platform."""
        android = [row for row in self.devices if row['platform'] == 'android']
        apple = [row for row in self.devices if row['platform'] != 'android']
        self.family.setVisible(bool(android and apple))
        for index, (name, rows) in enumerate((('apple', apple), ('android', android))):
            self.family.setTabText(index, f"{name.capitalize()} ({len(rows)})")
            self.family.setTabIcon(index, self.glyph(name))
        if not android or not apple:
            return self.devices
        return android if self.family.currentIndex() == 1 else apple

    def refresh(self):
        if self.job is not None:
            self.job.cancelled.set()
        self.loading = self.reading_expiries = True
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
                    self.transfers.labels = self.labels()
                    self.checking = False
                    self.check_statuses()
                elif kind == 'installs':
                    self.installs, self.loading = value, False
                    self.error = self.error or error
                elif kind == 'expiries':
                    self.expiries, self.reading_expiries = value, False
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
        if not self.loading and not self.checking and not self.reading_apps and not self.reading_expiries:
            self.timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        if self.job is None:
            self.refresh()
        else:
            self.check_statuses()
        self.status_timer.start()
        self.transfers.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.status_timer.stop()
        self.transfers.stop()

    def stop(self):
        self.status_timer.stop()
        self.transfers.stop()
        self.timer.stop()
        if self.job is not None:
            self.job.cancelled.set()

    # Every device ---------------------------------------------------------------

    def show_grid(self):
        """Apps down, devices across; drawn only while its tab shows."""
        if self.tabs.currentWidget() is not self.grid:
            return
        devices = self.shown_devices()
        held = {} if self.loading else {device['id']: {row['app']: row for row in self.device_builds(device['id'])}
                                        for device in devices}
        names = {app: row['project'] for rows in held.values() for app, row in rows.items()}
        self.grid.clear()
        self.grid.setColumnCount(len(devices) + 1)
        self.grid.setHeaderLabels(['App', *(device['label'] for device in devices)])
        for app, name in sorted(names.items(), key=lambda pair: (pair[1].casefold(), pair[0])):
            item = QTreeWidgetItem([name])
            item.setData(0, Qt.ItemDataRole.UserRole, app)
            item.setToolTip(0, app)
            for column, device in enumerate(devices, 1):
                row = held[device['id']].get(app)
                item.setData(column, Qt.ItemDataRole.UserRole, device['id'])
                if row is None:
                    item.setText(column, '—')
                    item.setToolTip(column, 'Not installed, as far as the Manager knows.')
                    continue
                _, text, colour = BUILD_STATES[row['build_status']]
                store = row.get('source') if row.get('source') in ('TestFlight', 'App Store', 'App Store / TestFlight') else ''
                item.setText(column, store or GRID_WORDS[row['build_status']])
                item.setIcon(column, self.icon(colour))
                item.setToolTip(column, version_text(row) + ' · ' + (store or text))
            self.grid.addTopLevelItem(item)
        for column in range(self.grid.columnCount()):
            self.grid.resizeColumnToContents(column)

    def open_cell(self, item, column):
        """Double-click: that device's own page."""
        device = item.data(column, Qt.ItemDataRole.UserRole) if column else None
        for index in range(self.list.topLevelItemCount()):
            if device and self.list.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole) == device:
                self.list.setCurrentItem(self.list.topLevelItem(index))
                self.tabs.setCurrentIndex(0)

    def cell_menu(self, device, app):
        """The app's own menu where the device has it; otherwise send it the newest build another device got."""
        row = next((row for row in self.device_builds(device) if row['app'] == app), None)
        if row is not None:
            return self.build_menu(device, row)
        from .latest_install import missing_reason
        menu = QMenu(self)
        platform = next(entry['platform'] for entry in self.devices if entry['id'] == device)
        known = next((row for row in self.installs if row['app'] == app and row['platform'] == platform), None)
        build = (known or {}).get('latest_build') or {}
        if self.busy(device, app):
            menu.addAction('Already being sent').setEnabled(False)
        elif not build.get('step') or missing_reason(known):
            menu.addAction('Install latest build').setEnabled(False)
            menu.addAction((missing_reason(known) if build.get('step') else '')
                           or 'No kept build to send. Start a run and choose this device.').setEnabled(False)
        else:
            menu.addAction('Install latest build', lambda: self.send_build(
                known['project_key'], build['run'], dict(build, app=app), [device]))
        return menu

    def grid_popup(self, point):
        item, column = self.grid.itemAt(point), self.grid.columnAt(point.x())
        if item is not None and column > 0 and not self.loading:
            self.popup(self.cell_menu(item.data(column, Qt.ItemDataRole.UserRole), item.data(0, Qt.ItemDataRole.UserRole)),
                       self.grid, point)

    # Sending builds -------------------------------------------------------------

    def count_transfers(self, count):
        self.tabs.setTabText(1, f'Transfers ({count})' if count else 'Transfers')

    def newer_builds(self, device):
        from .device_inventory import updatable
        return [] if self.loading else [row for row in self.device_builds(device) if updatable(row)]

    def busy(self, device, app=None):
        """Whether this app, or anything when app is None, is on its way to the device."""
        return (any(key == device and (app is None or name in (None, app)) for key, name in self.sending)
                or any(row.get('live') and row.get('device') == device and app in (None, row.get('app'))
                       for row in self.transfers.rows))

    def build_menu(self, device, row):
        """Right-click on an app: send its latest kept build to this device."""
        from .latest_install import missing_reason
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        if self.busy(device, row['app']):
            menu.addAction('Already being sent').setEnabled(False)
        elif row['build_status'] == 'latest':
            menu.addAction('Already the latest build').setEnabled(False)
        elif not row.get('latest_build'):
            action = menu.addAction('Install latest build')
            action.setEnabled(False)
            action.setToolTip('No build of this app is recorded in the saved runs. Start a run to build it.')
        elif missing_reason(row):
            menu.addAction('Install latest build').setEnabled(False)
            menu.addAction(missing_reason(row)).setEnabled(False)
        else:
            when = ago(row['latest_build'].get('built_at', ''))
            action = menu.addAction('Install latest build' + (f' · built {when}' if when else ''),
                                    lambda: self.request_install(device, row))
            action.setToolTip('Sends the newest kept build to this device. Nothing is built, and the app keeps its data.')
        return menu

    def device_menu(self, device):
        """Right-click on a device: send every newer build at once."""
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        from .latest_install import missing_reason
        newer = [row for row in self.newer_builds(device) if not self.busy(device, row['app'])]
        rows = [row for row in newer if not missing_reason(row)]
        gone = [row['project'] for row in newer if row not in rows]
        if rows:
            label = 'Install 1 newer build' if len(rows) == 1 else f'Install {len(rows)} newer builds'
            action = menu.addAction(label, lambda: self.install_latest(device, [row['app'] for row in rows]))
            action.setToolTip('\n'.join(row['project'] for row in rows))
        elif not gone:
            menu.addAction('Reading builds…' if self.loading else 'Builds are being sent' if self.busy(device) else
                           'No newer builds to install').setEnabled(False)
        if gone:
            menu.addAction('Newer build no longer kept, build again: ' + ', '.join(gone)).setEnabled(False)
        return menu

    def request_install(self, device, row):
        if row.get('source') in ('TestFlight', 'App Store', 'App Store / TestFlight'):
            answer = QMessageBox.question(self, 'Replace the store copy?',
                f"{row['project']} on this device came from {row['source']}. Installing the latest build replaces it "
                'with a development copy.', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.install_latest(device, [row['app']])

    def install_latest(self, device, apps):
        from .transfers_ui import InstallJob, install_arguments
        apps = [app for app in apps if not self.busy(device, app)]
        if not apps:
            return
        self.sending |= {(device, app) for app in apps}
        self.tabs.setCurrentIndex(1)
        self.transfers.say('Finding the latest build…' if len(apps) == 1 else 'Finding the latest builds…')
        InstallJob(install_arguments(self.registry.directory, device, apps), device, self.signals).start()

    def send_build(self, key, result, package, devices):
        """Send one saved run's build to each device; each device installs on its own."""
        from .transfers_ui import InstallJob, send_arguments
        for device in devices:
            if self.busy(device, package['app']) if package['app'] else False:
                continue
            self.sending.add((device, package['app']))
            InstallJob(send_arguments(self.registry.directory, device, key, result, package['sha256']), device,
                       self.signals).start()
        self.tabs.setCurrentIndex(1)
        self.transfers.say('Preparing the build…')

    def install_finished(self, device, problem):
        self.sending = {key for key in self.sending if key[0] != device}
        self.transfers.refresh()
        self.refresh()
        if problem:
            self.transfers.say(problem)

    def device_popup(self, point):
        item = self.list.itemAt(point)
        if item is not None:
            self.list.setCurrentItem(item)
            self.popup(self.device_menu(item.data(0, Qt.ItemDataRole.UserRole)), self.list, point)

    def build_popup(self, point):
        item, device = self.builds.itemAt(point), self.current_id()
        row = next((row for row in self.device_builds(device) if item and
                    row['app'] == item.data(0, Qt.ItemDataRole.UserRole)), None) if device else None
        if row is not None:
            self.popup(self.build_menu(device, row), self.builds, point)

    @staticmethod
    def popup(menu, view, point):
        menu.exec(view.viewport().mapToGlobal(point))
        menu.deleteLater()

    # Showing ------------------------------------------------------------------

    def labels(self):
        return {row['id']: row['label'] for row in self.devices}

    def device_builds(self, device):
        from .device_inventory import device_builds, live_device_builds
        row = next((row for row in self.devices if row['id'] == device), None)
        return live_device_builds(device_builds(self.installs, device), self.observed.get(device),
                                  row['platform'] if row else '', self.installs)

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
        from .workflow_icons import device_icon
        for order, row in enumerate(self.shown_devices()):
            item = SortedItem([row['label'], '', ''])
            model = (self.statuses.get(row['id']) or {}).get('model', '')
            item.setIcon(0, self.glyph(device_icon(row['platform'], model, row['label'])))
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
        self.show_grid()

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
        from .expiry import WARN_DAYS, days_left, left_text
        from .workflow_icons import SOURCES, install_source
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
                               ago(installed_at) or '—', install_source(row)])
            glyph, meaning = SOURCES.get(install_source(row), ('', 'The device does not say where this copy came from.'))
            if glyph:
                item.setIcon(5, self.glyph(glyph))
            item.setToolTip(5, meaning)
            item.setData(2, SORT_ROLE, built_at)
            item.setData(3, SORT_ROLE, rank)
            item.setData(4, SORT_ROLE, installed_at)
            item.setIcon(3, self.icon(colour))
            item.setToolTip(0, row['app'])
            item.setData(0, Qt.ItemDataRole.UserRole, row['app'])
            item.setToolTip(2, local_time(built_at) or 'Build time is unavailable in the saved records.')
            if installed_at:
                item.setToolTip(4, local_time(installed_at) + (' · ' + row['operation'] if row['operation'] else ''))
            days = None if install_source(row) not in ('Build Manager', 'Manager receipt') else days_left(
                self.expiries.get(row['sha256'], ''))
            if days is not None and days <= WARN_DAYS:
                item.setText(3, text + ' · ' + left_text(days))
                item.setIcon(3, self.icon(BUILD_STATES['source_differs'][2]))
            details = [f"Installed here: {version_text(row)}"]
            if days is not None:
                details.append('Its signing ' + left_text(days) + '; the app then stops opening until it is installed again.')
            if row['sha256']:
                details[0] += f", package {row['sha256'][:12]}"
            if newer := row.get('newer'):
                where = labels.get(newer['device'], newer['device'])
                detail = (f"Latest recorded: {version_text(newer)} on {where}, {local_time(newer['installed_at'])}"
                          if newer['installed_at'] else f"Latest build: made {local_time(newer['built_at'])}, not installed yet")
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
