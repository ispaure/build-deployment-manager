# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Choose which test devices get a saved run's build: those without the app first."""
from queue import Empty, Queue

from PySide6.QtCore import QRunnable, QThreadPool, QTimer, Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QLabel, QMessageBox, QTreeWidgetItem, QVBoxLayout)

from .home_ui import ago
from .ui_components import style_button
from .workflow_icons import device_icon, themed_icon

STORE = ('TestFlight', 'App Store', 'App Store / TestFlight')


class ReadDevices(QRunnable):
    """Devices and receipts first, then what reachable devices really hold."""

    def __init__(self, registry, key, packages, results):
        super().__init__()
        self.registry, self.key, self.packages, self.results = registry, key, packages, results

    def run(self):
        from .device_inventory import APPLE_SYSTEMS, apple_apps, catalog_devices, device_statuses, install_history
        from .latest_install import signing_issue
        try:
            platforms = {package['platform'] for package in self.packages}
            devices = [row for row in catalog_devices(self.registry.directory) if row['platform'] in platforms]
            issues = {(package['sha256'], row['id']): signing_issue(package, row['id'])
                      for package in self.packages for row in devices if row['platform'] == package['platform']}
            self.results.put(('devices', (devices, install_history(self.registry, only=self.key), issues)))
            statuses = device_statuses(devices)
            self.results.put(('statuses', statuses))
            names = {package['app']: package['title'] for package in self.packages if package['app']}
            for row in devices:
                if row['platform'] in APPLE_SYSTEMS and (statuses.get(row['id']) or {}).get('reachable'):
                    try:
                        self.results.put(('apps', (row['id'], apple_apps(row['id'], names))))
                    except Exception:  # its receipts still say what it has
                        continue
        except Exception as error:
            self.results.put(('error', str(error)))
        self.results.put(('done', None))


def holding(package, device, installs, observed):
    """(rank, words, source) for what a device has of this app; rank 0 means it does not have it."""
    recorded = next((row for row in installs if row['device'] == device and (
        row['app'] == package['app'] if package['app'] else row['platform'] == package['platform'])), None)
    if observed is not None and package['app']:
        app = observed.get(package['app'])
        if app is None:
            return 0, 'Not installed', ''
        same = recorded and (recorded['version'], recorded['build']) == (app.get('version'), app.get('build'))
        if app.get('source') in STORE or not same:
            words = ' '.join(part for part in (app.get('source') or 'Installed', app.get('version')) if part)
            return 1, words, app.get('source', '')
    if recorded is None:
        return 0, 'Not installed', ''
    if recorded['sha256'] and recorded['sha256'] == package['sha256']:
        return 2, 'Has this build', ''
    return 1, 'Has another build · ' + (ago(recorded['installed_at']) or 'earlier'), ''


class SendBuildDialog(QDialog):
    def __init__(self, registry, key, result, parent=None, *, start=True):
        super().__init__(parent)
        from .devices_ui import table
        from .latest_install import device_packages
        self.setWindowTitle('Send to device')
        self.packages = device_packages(result)
        self.devices, self.installs, self.issues, self.statuses, self.observed = [], [], {}, {}, {}
        self.marked, self.loading, self.results = set(), True, Queue()
        layout = QVBoxLayout(self)
        self.builds = QComboBox()
        self.builds.setAccessibleName('Build to send')
        names = [package['title'] + (' ' + package['version'] if package['version'] else '') for package in self.packages]
        for name, package in zip(names, self.packages):
            self.builds.addItem(name + (' · ' + package['name'] if names.count(name) > 1 else ''))
        self.heading = QLabel()
        layout.addWidget(self.heading)
        layout.addWidget(self.builds)
        self.builds.setVisible(len(self.packages) > 1)
        self.list = table(['Device', 'This app', 'Reachable'], 'Devices to send to')
        self.list.setSortingEnabled(False)  # devices without the app first
        self.list.itemChanged.connect(self.mark)
        layout.addWidget(self.list, 1)
        self.note = QLabel('Reading devices…')
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.send = style_button(self.buttons.addButton('Send', QDialogButtonBox.ButtonRole.AcceptRole), 'primary')
        self.buttons.accepted.connect(self.confirm)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.builds.currentIndexChanged.connect(lambda *_: (self.marked.clear(), self.show_devices()))
        self.resize(560, 420)
        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self.collect)
        self.show_devices()
        if start:
            self.timer.start()
            QThreadPool.globalInstance().start(ReadDevices(registry, key, self.packages, self.results))

    def package(self):
        return self.packages[max(0, self.builds.currentIndex())]

    def collect(self):
        while True:
            try:
                kind, value = self.results.get_nowait()
            except Empty:
                return
            if kind == 'devices':
                self.devices, self.installs, self.issues = value
                self.loading = False
            elif kind == 'statuses':
                self.statuses = value
            elif kind == 'apps':
                self.observed[value[0]] = value[1]
            elif kind == 'error':
                self.loading = False
                self.note.setText('Devices could not be read: ' + value)
                return
            else:
                self.timer.stop()
            self.show_devices()

    def rows(self):
        """[(device, rank, words, source, issue)]: signed ones without the app, then the others, unsigned last."""
        package = self.package()
        found = []
        for device in self.devices:
            if device['platform'] == package['platform']:
                rank, words, source = holding(package, device['id'], self.installs, self.observed.get(device['id']))
                found.append((device, rank, words, source, self.issues.get((package['sha256'], device['id']), '')))
        return sorted(found, key=lambda row: (bool(row[4]), row[1], row[0]['label'].casefold()))

    def show_devices(self):
        package = self.package()
        self.heading.setText('Send ' + package['title'] + ' to:')
        self.list.blockSignals(True)
        self.list.clear()
        rows = self.rows()
        for device, _, words, _, issue in rows:
            status = self.statuses.get(device['id'])
            reach = '…' if status is None else 'Yes' if status.get('reachable') else 'No'
            item = QTreeWidgetItem([device['label'], 'Not signed for it' if issue else words, reach])
            item.setData(0, Qt.ItemDataRole.UserRole, device['id'])
            model = (status or {}).get('model', '')
            item.setIcon(0, themed_icon(device_icon(device['platform'], model, device['label']),
                                        self.palette().text().color(), max(2, self.devicePixelRatioF())))
            item.setToolTip(1, issue)
            if issue:
                item.setDisabled(True)
            else:
                item.setCheckState(0, Qt.CheckState.Checked if device['id'] in self.marked else Qt.CheckState.Unchecked)
            self.list.addTopLevelItem(item)
        self.list.blockSignals(False)
        if not self.loading:
            self.note.setText('No listed device takes this build. Add one in Manager settings › Devices.' if not rows else
                              'Build the app again to include the devices it is not signed for.' if any(row[4] for row in rows)
                              else 'A locked device is waited for, up to 10 minutes. One that cannot be reached fails; send again once it is back.')
        self.update_send()

    def mark(self, item, column=0):
        if column == 0:
            device = item.data(0, Qt.ItemDataRole.UserRole)
            (self.marked.add if item.checkState(0) == Qt.CheckState.Checked else self.marked.discard)(device)
            self.update_send()

    def update_send(self):
        count = len(self.chosen())
        self.send.setText('Send' if not count else 'Send to 1 device' if count == 1 else f'Send to {count} devices')
        self.send.setEnabled(bool(count))

    def chosen(self):
        return [row[0]['id'] for row in self.rows() if row[0]['id'] in self.marked and not row[4]]

    def names(self):
        chosen = self.chosen()
        return ' and '.join(row['label'] for row in self.devices if row['id'] in chosen)

    def confirm(self):
        store = [row[0]['label'] for row in self.rows() if row[0]['id'] in self.marked and row[3] in STORE]
        if store and QMessageBox.question(
                self, 'Replace the store copy?', 'This replaces the TestFlight or App Store copy with a development copy on: '
                + ', '.join(store) + '.', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        self.accept()

    def done(self, result):
        self.timer.stop()
        super().done(result)
