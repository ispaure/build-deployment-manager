# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Manager-wide accounts, test machines and devices that every project picks from."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from .settings import SettingsStore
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
            # (shown, full) pairs show a short form and keep the whole value as a tooltip.
            text, full = text if isinstance(text, tuple) else (text, text)
            item = QTableWidgetItem(text)
            item.setToolTip(full)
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
            from .ui_components import error_details, show_error
            show_error(self, 'Setting not saved', str(error), error_details(error))
            return False
        self.refresh()
        return True

    def edit(self):
        pass


# Services in the order people set them up; the list always shows every one.
SERVICE_ORDER = ('testflight', 'firebase', 'google-play', 'github')
LOGIN_METHODS = {'protected-file': 'Credential file', 'firebase-cli': 'Firebase CLI login',
                 'credential-helper': 'Git credential helper', 'environment-name': 'Environment variable'}


def account_summary(row):
    """Readable (label, value, tooltip) facts and an overall (state, text) for one account."""
    facts = [('Login method', LOGIN_METHODS.get(row.get('kind'), row.get('kind', '')), '')]
    reference = row.get('reference', '')
    problems = []
    if row.get('kind') == 'protected-file':
        found = Path(reference).expanduser().is_file() if reference else False
        facts.append(('Credential file', Path(reference).name if reference else 'Not chosen', reference))
        if not found:
            problems.append('credential file missing')
        if row.get('key'):
            facts.append(('API key file', Path(row['key']).name, row['key']))
            if not Path(row['key']).expanduser().is_file():
                problems.append('API key file missing')
    elif row.get('kind') == 'environment-name':
        facts.append(('Variable', reference, ''))
    elif row.get('kind') == 'credential-helper' and reference not in ('', 'credential-helper'):
        facts.append(('Login', reference, ''))
    if row.get('project_id'):
        facts.append(('Firebase project', row['project_id'], ''))
    if row.get('provider') in ('firebase', 'testflight'):
        facts.append(('Tester groups', ', '.join(row.get('groups', [])) or 'None listed', ''))
    if problems:
        return facts, ('problem', problems[0][:1].upper() + problems[0][1:])
    if row.get('kind') == 'protected-file':
        return facts, ('ready', 'Files found · access is checked when a project uses it')
    return facts, ('ready', 'Login checked when a project uses it')


class AccountsPage(_Page):
    """Accounts grouped by service, with the selected one described beside the list.

    A table put every attribute in a column; most apply to one service only.
    """
    intro = ('Accounts are shared by every project. Each project picks which account a service uses; '
             'app IDs stay in the project.')
    headers = ('Name',)

    def __init__(self, store, parent=None):
        super().__init__(store, parent)
        from PySide6.QtWidgets import QSplitter, QTreeWidget, QFrame
        self.table.hide()
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(12)
        self.tree.setAccessibleName('Accounts by service')
        self.tree.setStyleSheet('QTreeWidget::item { padding: 4px 2px; }')
        self.tree.currentItemChanged.connect(lambda *_: self.show_selected())
        self.tree.itemDoubleClicked.connect(lambda item, _column: self.activate(item))
        self.details = QFrame()
        self.details.setObjectName('accountDetails')
        self.details.setStyleSheet('#accountDetails { background: palette(base); border: 1px solid palette(mid); '
                                   'border-radius: 8px; }')
        details = QVBoxLayout(self.details)
        details.setContentsMargins(16, 14, 16, 14)
        self.title = QLabel()
        self.title.setStyleSheet('font-size: 15px; font-weight: 600;')
        self.service = QLabel()
        self.service.setStyleSheet('color: palette(placeholder-text);')
        self.state = QLabel()
        self.state.setWordWrap(True)
        self.facts = QFormLayout()
        self.facts.setHorizontalSpacing(16)
        self.facts.setVerticalSpacing(8)
        self.empty = QLabel()
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet('color: palette(placeholder-text); font-style: italic;')
        actions = QHBoxLayout()
        self.edit_button = QPushButton('Edit…')
        self.edit_button.clicked.connect(self.edit)
        self.remove_button = QPushButton('Remove')
        self.remove_button.clicked.connect(self.remove)
        self.add_here = QPushButton()
        self.add_here.clicked.connect(lambda: self.add(self.selected_service()))
        for button in (self.add_here, self.edit_button, self.remove_button):
            actions.addWidget(button)
        actions.addStretch()
        for widget in (self.title, self.service, self.state):
            details.addWidget(widget)
        details.addSpacing(6)
        details.addLayout(self.facts)
        details.addWidget(self.empty)
        details.addStretch()
        details.addLayout(actions)
        splitter = QSplitter()
        splitter.addWidget(self.tree)
        splitter.addWidget(self.details)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([260, 520])
        splitter.setChildrenCollapsible(False)
        self.layout().insertWidget(self.layout().indexOf(self.table), splitter, 1)
        self.button('Add account…', lambda: self.add(None))
        self.buttons.addStretch()
        self.accounts = {}
        self.refresh()

    def refresh(self):
        try:
            accounts = self.store.read()['accounts']
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            from .ui_components import error_details, show_error
            show_error(self, 'Manager settings could not be read', str(error), error_details(error))
            return
        from PySide6.QtWidgets import QTreeWidgetItem
        from PySide6.QtGui import QFont
        previous = self.selected_key()
        self.accounts = accounts
        self.tree.clear()
        current = None
        services = list(SERVICE_ORDER) + sorted({row['provider'] for row in accounts.values()} - set(SERVICE_ORDER))
        for service in services:
            heading = QTreeWidgetItem([PROVIDER_LABELS.get(service, service)])
            font = QFont(heading.font(0)); font.setBold(True); heading.setFont(0, font)
            heading.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.tree.addTopLevelItem(heading)
            names = sorted((name for name, row in accounts.items() if row.get('provider') == service), key=str.casefold)
            for name in names:
                _facts, (state, text) = account_summary(accounts[name])
                item = QTreeWidgetItem([('⚠︎  ' if state == 'problem' else '') + name])
                item.setData(0, Qt.ItemDataRole.UserRole, ('account', name))
                item.setToolTip(0, text)
                heading.addChild(item)
                if current is None:
                    current = item
            if not names:
                item = QTreeWidgetItem(['Add ' + PROVIDER_LABELS.get(service, service) + ' account…'])
                item.setData(0, Qt.ItemDataRole.UserRole, ('service', service))
                item.setForeground(0, self.palette().placeholderText())
                heading.addChild(item)
        self.tree.expandAll()
        if previous:
            current = next((item for item in self.items() if item.data(0, Qt.ItemDataRole.UserRole) == ('account', previous)), current)
        if current is None:
            current = next(iter(self.items()), None)
        if current is not None:
            self.tree.setCurrentItem(current)
        self.show_selected()

    def items(self):
        for index in range(self.tree.topLevelItemCount()):
            heading = self.tree.topLevelItem(index)
            for child in range(heading.childCount()):
                yield heading.child(child)

    def selection(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None

    def selected_key(self):
        selected = self.selection()
        return selected[1] if selected and selected[0] == 'account' else None

    def selected_service(self):
        selected = self.selection()
        if selected and selected[0] == 'service':
            return selected[1]
        key = self.selected_key()
        return self.accounts.get(key, {}).get('provider') if key else None

    def show_selected(self):
        while self.facts.rowCount():
            self.facts.removeRow(0)
        key, service = self.selected_key(), self.selected_service()
        self.edit_button.setVisible(bool(key))
        self.remove_button.setVisible(bool(key))
        self.add_here.setVisible(not key and bool(service))
        self.empty.setVisible(not key)
        self.state.setVisible(bool(key))
        if not key:
            label = PROVIDER_LABELS.get(service, service or '')
            self.title.setText(label or 'Accounts')
            self.service.setText('No account yet' if service else '')
            self.add_here.setText('Add ' + label + ' account…')
            self.empty.setText({
                'testflight': 'An App Store Connect API key lets projects upload iOS builds to TestFlight.',
                'firebase': 'A Firebase CLI login and project let projects send Android builds to testers.',
                'google-play': 'A Google Play service account lets projects release to Play testing tracks.',
                'github': 'A GitHub login lets projects create releases and run hosted workflows.',
            }.get(service, 'Choose a service on the left.'))
            return
        row = self.accounts[key]
        facts, (state, text) = account_summary(row)
        self.title.setText(key)
        self.service.setText(PROVIDER_LABELS.get(row.get('provider'), row.get('provider', '')))
        colour = '#b3261e' if state == 'problem' else '#2e7d32'
        self.state.setText(('⚠︎ ' if state == 'problem' else '● ') + text)
        self.state.setStyleSheet(f'color: {colour};')
        for label, value, tooltip in facts:
            shown = QLabel(value)
            shown.setWordWrap(True)
            shown.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            shown.setToolTip(tooltip)
            if value in ('None listed', 'Not chosen'):
                shown.setStyleSheet('color: palette(placeholder-text); font-style: italic;')
            name = QLabel(label)
            name.setStyleSheet('color: palette(placeholder-text);')
            self.facts.addRow(name, shown)

    def activate(self, item):
        kind, value = item.data(0, Qt.ItemDataRole.UserRole) or (None, None)
        if kind == 'account':
            self.edit()
        elif kind == 'service':
            self.add(value)

    def add(self, service=None):
        from .accounts_ui import AccountsDialog
        dialog = AccountsDialog(self.store, None, self, providers=(service,) if service else None)
        dialog.setWindowTitle('Add ' + PROVIDER_LABELS.get(service, '') + ' account' if service else 'Add account')
        self.focus_dialog(dialog, single_service=bool(service))
        if dialog.exec():
            self.refresh()

    def edit(self):
        key = self.selected_key()
        if not key:
            return self.add(self.selected_service())
        from .accounts_ui import AccountsDialog
        dialog = AccountsDialog(self.store, None, self, providers=(self.accounts[key]['provider'],))
        dialog.setWindowTitle('Edit ' + key)
        dialog.select(key)
        self.focus_dialog(dialog, single_service=True)
        if dialog.exec():
            self.refresh()

    @staticmethod
    def focus_dialog(dialog, *, single_service):
        # The page already chose the account and service; the dialog edits just that one.
        dialog.form.setRowVisible(dialog.accounts, False)
        dialog.form.setRowVisible(dialog.provider, not single_service)

    def remove(self):
        key = self.selected_key()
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
            from .ui_components import error_details, show_error
            show_error(self, 'Manager settings could not be read', str(error), error_details(error))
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
             'chooses which of these devices receive its builds. A device opens the app after an install only '
             'when "Open after install" is Yes; with No, people and agents leave it closed unless the owner '
             'asks for that device.')
    headers = ('Name', 'Platform', 'Device ID', 'Open after install')
    from .device_catalog import PLATFORM_LABELS as platforms

    def __init__(self, store, parent=None):
        super().__init__(store, parent)
        self.button('Add…', self.add)
        self.button('Rename…', self.edit)
        self.button('Open after install…', self.toggle_open)
        self.button('Remove', self.remove)
        self.buttons.addStretch()
        self.refresh()

    def path(self, platform):
        return Path(self.store.directory) / 'configuration' / 'devices' / (platform + '.ini')

    def read_catalog(self, platform):
        from .device_catalog import read_device_catalog
        path = self.path(platform)
        return read_device_catalog(path) if path.is_file() else ({}, {})

    def read(self, platform):
        return self.read_catalog(platform)[0]

    def write(self, platform, labels, opens=None):
        from .device_catalog import device_catalog_text, read_device_catalog
        if opens is None:
            opens = self.read_catalog(platform)[1]   # a new device starts at No
        path = self.path(platform)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.ini.tmp')
        temporary.write_text(device_catalog_text(labels, opens), encoding='utf-8')
        read_device_catalog(temporary)
        temporary.replace(path)

    def refresh(self):
        rows = []
        try:
            for platform, label in self.platforms.items():
                labels, opens = self.read_catalog(platform)
                for key, name in labels.items():
                    rows.append(((platform, key), (name, label, key, 'Yes' if opens[key] else 'No')))
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            from .ui_components import error_details, show_error
            show_error(self, 'Device list could not be read', str(error), error_details(error))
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

    def toggle_open(self):
        selected = _selected(self.table)
        if not selected:
            return
        platform, key = selected
        labels, opens = self.read_catalog(platform)
        now = not opens.get(key, False)
        question = (f'Open the app on {labels.get(key, key)} after Build Manager installs it?' if now else
                    f'Leave the app closed on {labels.get(key, key)} after installs? People and agents then '
                    'open it only when the owner asks for this device.')
        if QMessageBox.question(self, 'Open after install', question) == QMessageBox.StandardButton.Yes:
            self.guarded(lambda: self.write(platform, labels, dict(opens, **{key: now})))

    def remove(self):
        selected = _selected(self.table)
        if selected and QMessageBox.question(self, 'Remove device?',
                'Remove this device from the Manager list?') == QMessageBox.StandardButton.Yes:
            platform, key = selected
            self.guarded(lambda: self.write(platform, {name: label for name, label in self.read(platform).items()
                                                       if name != key}))


class AppleSigningPage(_Page):
    """The general Apple signing team and profile style that projects without their own inherit."""
    intro = ('Apple signing here applies to every project that has no team of its own. A project\'s '
             'Project settings › Apple signing rows show an inherited value as coming from the Manager '
             'general setting; Reset there, or below, returns a project to it.')
    headers = ('Project', 'Team ID', 'Team from', 'Development profile', 'Profile from')
    ORIGINS = dict(project='Project setting', general='Manager general setting', default='Not set')
    STYLES = (('Automatic', 'automatic'),)

    def __init__(self, store, parent=None, *, registry=None, general_path=None):
        from . import apple_signing
        self.general_path = general_path or apple_signing.general_path()
        if registry is None:
            from .registry import Registry
            registry = Registry(store.directory)
        self.registry = registry
        super().__init__(store, parent)
        form = QFormLayout()
        self.team = QLineEdit()
        self.team.setPlaceholderText('10 letters and digits, for example ABCDE12345')
        self.team.setAccessibleName('General Apple team ID')
        self.style = QComboBox()
        self.style.setAccessibleName('General profile style')
        for label, value in self.STYLES:
            self.style.addItem(label, value)
        form.addRow('Team ID', self.team)
        form.addRow('Development profile', self.style)
        self.layout().insertLayout(1, form)
        self.save_button = self.button('Save', lambda: self.guarded(self.save))
        self.reset_button = self.button('Reset project to general', lambda: self.guarded(self.reset))
        self.buttons.addStretch()
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.load()
        self.refresh()

    def load(self):
        from . import apple_signing
        saved = apple_signing.general(self.general_path)
        self.team.setText(saved.get('apple.team', ''))
        self.style.setCurrentIndex(max(0, self.style.findData(saved.get('apple.profile', 'automatic'))))

    def save(self):
        from . import apple_signing
        apple_signing.save_general(team=self.team.text().strip().upper(), style=self.style.currentData(),
                                   path=self.general_path)
        self.status.setText('Saved. Projects without their own team now use it.')

    def rows(self):
        from . import apple_signing
        try:
            return apple_signing.project_rows(self.registry, apple_signing.general(self.general_path))
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return []

    def refresh(self):
        def profile(value):
            return 'Automatic' if value == 'automatic' else value
        self.project_rows = {row['key']: row for row in self.rows()}
        _fill(self.table, [(key, (row['project'], row['team'] or '—', self.ORIGINS[row['team_origin']],
                                  profile(row['profile']), self.ORIGINS[row['profile_origin']]))
                           for key, row in self.project_rows.items()])
        self.selection_changed()

    def selection_changed(self):
        row = self.project_rows.get(_selected(self.table))
        self.reset_button.setEnabled(bool(row) and 'project' in (row['team_origin'], row['profile_origin']))

    def reset(self):
        key = _selected(self.table)
        row = self.project_rows.get(key)
        if not row:
            return
        if QMessageBox.question(self, 'Reset Apple signing?',
                f'Remove “{row["project"]}”\'s own team and profile so it uses the general setting?'
                ) != QMessageBox.StandardButton.Yes:
            return
        from . import apple_signing
        apple_signing.reset_project(self.registry, key)


def shared_pages(directory=None):
    store = SettingsStore(directory)
    return (('Accounts', AccountsPage(store)), ('Test machines', MachinesPage(store)), ('Devices', DevicesPage(store)),
            ('Apple signing', AppleSigningPage(store)))
