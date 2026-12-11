# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Manager-wide accounts, test machines and devices that every project picks from."""
import configparser
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from .settings import SettingsStore, reference_status
from .shared_resources import MACHINE_KINDS, PROVIDER_LABELS
from .ui_components import style_dialog_buttons, style_utilities


def _table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def _fill(table, rows):
    table.setRowCount(0)
    for key, cells in rows:
        row = table.rowCount()
        table.insertRow(row)
        for column, text in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, key)
            table.setItem(row, column, item)


def _selected(table):
    items = table.selectedItems()
    return items[0].data(Qt.ItemDataRole.UserRole) if items else None


class _Page(QWidget):
    intro = ''

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        layout = QVBoxLayout(self)
        intro = QLabel(self.intro)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.table = _table(self.headers)
        layout.addWidget(self.table, 1)
        self.buttons = QHBoxLayout()
        layout.addLayout(self.buttons)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table.doubleClicked.connect(lambda *_: self.edit())

    def button(self, text, action):
        button = QPushButton(text)
        button.clicked.connect(action)
        self.buttons.addWidget(button)
        return button

    def guarded(self, action):
        try:
            action()
        except (OSError, ValueError, RuntimeError) as error:
            self.status.setText(str(error))
            return False
        self.refresh()
        return True

    def edit(self):
        pass


class AccountsPage(_Page):
    intro = ('Accounts are shared by every project: an App Store Connect API key, a Firebase login, '
             'a Google Play service account or a GitHub login. Project settings pick one from a list; '
             'destinations such as app IDs and groups stay in each project.')
    headers = ('Name', 'Service', 'Reference', 'Status')

    def __init__(self, store, parent=None):
        super().__init__(store, parent)
        self.button('Add…', self.add)
        self.button('Edit…', self.edit)
        self.button('Remove', self.remove)
        self.buttons.addStretch()
        self.refresh()

    def refresh(self):
        try:
            accounts = self.store.read()['accounts']
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        rows = []
        for name, row in sorted(accounts.items(), key=lambda item: item[0].casefold()):
            reference = row.get('reference', '')
            if row.get('kind') == 'protected-file':
                status = reference_status(reference)
                if row.get('key'):
                    status += '; API key ' + reference_status(row['key'])
            else:
                status = 'login method; verified by each project'
            if row.get('project_id'):
                reference = row['project_id'] + ' · ' + reference
            rows.append((name, (name, PROVIDER_LABELS.get(row['provider'], row['provider']), reference, status)))
        _fill(self.table, rows)

    def add(self):
        from .accounts_ui import AccountsDialog
        if AccountsDialog(self.store, None, self).exec():
            self.refresh()

    def edit(self):
        key = _selected(self.table)
        if not key:
            return self.add()
        from .accounts_ui import AccountsDialog
        dialog = AccountsDialog(self.store, None, self)
        dialog.select(key)
        if dialog.exec():
            self.refresh()

    def remove(self):
        key = _selected(self.table)
        if key and QMessageBox.question(self, 'Remove account?',
                f'Remove “{key}” from the Manager? Its credential files are kept; '
                'projects that use it keep their current values.') == QMessageBox.StandardButton.Yes:
            self.guarded(lambda: self.store.remove_account(key))


class MachineDialog(QDialog):
    def __init__(self, store, name='', row=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle('Test machine')
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.name = QLineEdit(name)
        self.name.setPlaceholderText('For example: Windows 11 test machine')
        self.kind = QComboBox()
        for key, label in MACHINE_KINDS.items():
            self.kind.addItem(label, key)
        self.vm = QComboBox()
        self.vm.setEditable(True)
        self.vm.setToolTip('Parallels virtual machine; or paste its UUID.')
        self.notes = QLineEdit((row or {}).get('notes', ''))
        form.addRow('Name', self.name)
        form.addRow('Operating system', self.kind)
        form.addRow('Parallels VM', self.vm)
        form.addRow('Notes', self.notes)
        self.status = QLabel('Listing Parallels virtual machines does not start them.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        try:
            from .parallels import Parallels
            for item in Parallels().inventory():
                self.vm.addItem(f"{item['name']} ({item['status']})", item['uuid'].strip('{}'))
        except (OSError, ValueError, RuntimeError) as error:
            self.status.setText(str(error))
        if row:
            self.kind.setCurrentIndex(self.kind.findData(row['kind']))
            index = self.vm.findData(row['uuid'])
            if index < 0:
                self.vm.addItem(row['uuid'], row['uuid'])
                index = self.vm.count() - 1
            self.vm.setCurrentIndex(index)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        style_dialog_buttons(buttons)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.original = name
        style_utilities(self)

    def save(self):
        uuid = self.vm.currentData() if self.vm.currentText() == self.vm.itemText(self.vm.currentIndex()) else None
        uuid = uuid or self.vm.currentText().strip()
        try:
            self.store.save_machine(self.name.text(), kind=self.kind.currentData(), uuid=uuid,
                                    notes=self.notes.text().strip())
            if self.original and self.original != self.name.text().strip():
                self.store.remove_machine(self.original)
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.accept()


class MachinesPage(_Page):
    intro = ('Test machines are shared by every project. Project settings pick the Windows or Linux '
             'machine from this list. Add any Parallels virtual machine here; creating and preparing '
             "the Manager's own dedicated machines stays under Dedicated machines.")
    headers = ('Name', 'Operating system', 'Parallels VM', 'Notes')

    def __init__(self, store, parent=None):
        super().__init__(store, parent)
        self.button('Add…', self.add)
        self.button('Edit…', self.edit)
        self.button('Remove', self.remove)
        self.buttons.addStretch()
        self.button('Dedicated machines…', self.dedicated)
        self.refresh()

    def refresh(self):
        try:
            machines = self.store.read()['machines']
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        _fill(self.table, [(name, (name, MACHINE_KINDS[row['kind']], row['uuid'], row.get('notes', '')))
                           for name, row in sorted(machines.items(), key=lambda item: item[0].casefold())])

    def add(self):
        if MachineDialog(self.store, parent=self).exec():
            self.refresh()

    def edit(self):
        key = _selected(self.table)
        if not key:
            return self.add()
        if MachineDialog(self.store, key, self.store.read()['machines'][key], self).exec():
            self.refresh()

    def remove(self):
        key = _selected(self.table)
        if key and QMessageBox.question(self, 'Remove test machine?',
                f'Remove “{key}” from the Manager list? The virtual machine itself is not changed.'
                ) == QMessageBox.StandardButton.Yes:
            self.guarded(lambda: self.store.remove_machine(key))

    def dedicated(self):
        from .vm_ui import VMDialog
        VMDialog(self).exec()


class DevicesPage(_Page):
    intro = ('Physical test devices are shared by every project. Name a device once here; each project '
             'chooses which of these devices receive its builds.')
    headers = ('Name', 'Platform', 'Device ID')
    platforms = {'ios': 'iPhone / iPad', 'android': 'Android'}

    def __init__(self, store, parent=None):
        super().__init__(store, parent)
        self.button('Add…', self.add)
        self.button('Rename…', self.edit)
        self.button('Remove', self.remove)
        self.buttons.addStretch()
        self.refresh()

    def path(self, platform):
        return Path(self.store.directory) / 'configuration' / 'devices' / (platform + '.ini')

    def read(self, platform):
        from .device_catalog import read_device_labels
        path = self.path(platform)
        return read_device_labels(path) if path.is_file() else {}

    def write(self, platform, labels):
        from .device_catalog import read_device_labels
        parser = configparser.ConfigParser(interpolation=None, delimiters=('=',))
        parser.optionxform = str
        parser['devices'] = labels
        path = self.path(platform)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.ini.tmp')
        with temporary.open('w', encoding='utf-8') as stream:
            parser.write(stream)
        read_device_labels(temporary)
        temporary.replace(path)

    def refresh(self):
        rows = []
        try:
            for platform, label in self.platforms.items():
                for key, name in self.read(platform).items():
                    rows.append(((platform, key), (name, label, key)))
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
        _fill(self.table, sorted(rows, key=lambda row: row[1][0].casefold()))

    def add(self):
        platform, accepted = QInputDialog.getItem(self, 'Add device', 'Platform', list(self.platforms.values()), 0, False)
        if not accepted:
            return
        platform = next(key for key, label in self.platforms.items() if label == platform)
        key, accepted = QInputDialog.getText(self, 'Add device', 'Device ID (UDID or Android serial)')
        if not accepted or not key.strip():
            return
        name, accepted = QInputDialog.getText(self, 'Add device', 'Name')
        if accepted and name.strip():
            self.guarded(lambda: self.write(platform, dict(self.read(platform), **{key.strip(): name.strip()})))

    def edit(self):
        selected = _selected(self.table)
        if not selected:
            return self.add()
        platform, key = selected
        labels = self.read(platform)
        name, accepted = QInputDialog.getText(self, 'Rename device', 'Name', text=labels.get(key, ''))
        if accepted and name.strip():
            self.guarded(lambda: self.write(platform, dict(labels, **{key: name.strip()})))

    def remove(self):
        selected = _selected(self.table)
        if selected and QMessageBox.question(self, 'Remove device?',
                'Remove this device from the Manager list?') == QMessageBox.StandardButton.Yes:
            platform, key = selected
            self.guarded(lambda: self.write(platform, {name: label for name, label in self.read(platform).items()
                                                       if name != key}))


def shared_pages(directory=None):
    store = SettingsStore(directory)
    return (('Accounts', AccountsPage(store)), ('Test machines', MachinesPage(store)), ('Devices', DevicesPage(store)))
