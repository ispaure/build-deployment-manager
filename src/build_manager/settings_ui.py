# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Asynchronous settings editor; project code never runs on the Qt thread."""
from pathlib import Path
from queue import Empty, Queue
from threading import Event
import os

from PySide6.QtCore import QRunnable, QSignalBlocker, QThreadPool, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox,
    QSplitter, QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from commonUtils.ui.pyside import resizable_scroll_area

from .app_store_connect import KEY_FIELD, REFERENCE_FIELD, key_pair_problem
from .redaction import Redactor
from .providers import CAPABILITIES, DELIVERY_LABELS, setting_help
from .settings import setting_reset, validate_settings_resets
from .ui_components import style_button, style_dialog_buttons, search_shortcut, HeadingLabel, style_utilities


RUN_DEFAULTS = ('Run defaults',)
DELIVERY = ('Delivery',)
ENVIRONMENTS = 'Environments & tools'
BUILDS = 'Builds & signing'
ADVANCED = 'Advanced'
INTENTS = ('Run defaults', ENVIRONMENTS, BUILDS, 'Delivery', ADVANCED)
SETTING_SECTIONS = {
    'tools': (ENVIRONMENTS, 'Tools and runtimes'), 'ios': (ENVIRONMENTS, 'iOS simulators'),
    'android': (ENVIRONMENTS, 'Android emulator'), 'vm': (ENVIRONMENTS, 'Virtual machines'),
    'host': (ENVIRONMENTS, 'Host capabilities'), 'testing': (ENVIRONMENTS, 'Test environments'),
    'app': (BUILDS, 'App version'), 'build': (BUILDS, 'Build numbers'), 'signing': (BUILDS, 'Apple signing'),
    'submodules': (BUILDS, 'Submodules'),
    'auth': (*DELIVERY, 'Account references'),
    'distribution': (*DELIVERY, 'Store publication'),
    'project': (ADVANCED, 'Project identity'), 'config': (ADVANCED, 'Local settings'),
    'storage': (ADVANCED, 'Storage settings'),
}


# Which service's page holds each account choice: the account itself lives in
# Manager settings; a project only picks which one this service uses.
ACCOUNT_CHOICES = {'auth.testflight_reference': 'testflight', 'auth.key_reference': 'testflight',
                   'auth.google_play_reference': 'google-play', 'auth.github_reference': 'github',
                   'auth.github_kind': 'github', 'auth.reference_status': 'testflight'}


def delivery_provider(prefix):
    return prefix.replace('_', '-')


def declared_page(entry):
    """An adapter may place a field explicitly: "page": ["Environments & tools", "Windows"]."""
    page = entry.get('page')
    if (isinstance(page, (list, tuple)) and len(page) == 2 and page[0] in INTENTS
            and isinstance(page[1], str) and page[1].strip()):
        return tuple(page)
    return None


def setting_section(name, entry, run_fields):
    if declared_page(entry):
        return declared_page(entry)
    if entry.get('section') == 'Legacy':
        # Unused compatibility fields stay reachable without crowding live pages.
        return (ADVANCED, 'Legacy')
    if name in ACCOUNT_CHOICES and ACCOUNT_CHOICES[name] in DELIVERY_LABELS:
        return (*DELIVERY, DELIVERY_LABELS[ACCOUNT_CHOICES[name]])
    prefix, separator, _ = name.partition('.')
    # A service's project defaults live on its own Delivery page even when
    # Choose work can override them per preset or run (Firebase group).
    if separator and delivery_provider(prefix) in DELIVERY_LABELS:
        return (*DELIVERY, DELIVERY_LABELS[delivery_provider(prefix)])
    if (name in run_fields and prefix != 'apple') or entry.get('section') in ('Defaults for new runs', 'Run defaults'):
        return RUN_DEFAULTS
    if name in ('distribution.app-store', 'distribution.google-play'):
        return (*DELIVERY, DELIVERY_LABELS[name.partition('.')[2]])
    if name in ('ios.team', 'ios.profile'):
        return SETTING_SECTIONS['signing']
    if separator and prefix in SETTING_SECTIONS:
        return SETTING_SECTIONS[prefix]
    label = entry.get('section', prefix.replace('_', ' ').title())
    return (label,) if label in INTENTS else (ADVANCED, label)


def control_value(control):
    if isinstance(control, QCheckBox):
        return control.isChecked()
    if isinstance(control, QSpinBox):
        return control.value()
    if isinstance(control, QComboBox):
        return control.currentText()
    if isinstance(control, QPlainTextEdit):
        return control.toPlainText()
    return control.text()


def set_control_value(control, value):
    with QSignalBlocker(control):
        if isinstance(control, QCheckBox):
            control.setChecked(value)
        elif isinstance(control, QSpinBox):
            control.setValue(value)
        elif isinstance(control, QComboBox):
            value = str(value)
            if control.findText(value) < 0:
                control.addItem(value)
            control.setCurrentText(value)
        elif isinstance(control, QPlainTextEdit):
            control.setPlainText(str(value))
        else:
            control.setText(str(value))


def plain_label(text):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


# The App Store Connect account file and its key file override; they must name one key.
PAIR_FIELDS = (REFERENCE_FIELD, KEY_FIELD)


def hint_label(text, *, italic=True):
    """Secondary text under a field: grey (and italic for descriptions) so it reads like a tooltip."""
    from PySide6.QtGui import QPalette
    label = plain_label(text)
    font = label.font()
    font.setItalic(italic)
    label.setFont(font)
    palette = label.palette()
    palette.setColor(QPalette.ColorRole.WindowText, palette.color(QPalette.ColorRole.PlaceholderText))
    label.setPalette(palette)
    label.setProperty('settingsHint', True)
    return label


class SharedPicker(QComboBox):
    """Pick a Manager account or machine by name. New entries are added in Manager settings, not typed here."""
    ADD = object()

    def __init__(self, control, source, options, empty_label, label, on_add):
        super().__init__()
        self.control, self.source, self.empty_label, self.on_add = control, source, empty_label, on_add
        self.custom_widgets = []
        self.setAccessibleName('Manager entry for ' + label)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(20)
        self.activated.connect(self.chosen)
        control.textChanged.connect(self.sync)
        self.set_options(options)

    def set_options(self, options):
        self.options = list(options)
        self.sync()

    def attach(self, widgets):
        self.custom_widgets = widgets
        self.sync()

    def chosen(self, index):
        value = self.itemData(index)
        if value is self.ADD:
            self.sync()
            self.on_add(self)
        elif value is not None:
            self.control.setText(value)

    def sync(self, *_):
        text = self.control.text().strip()
        with QSignalBlocker(self):
            self.clear()
            for title, value in self.options:
                self.addItem(title, value)
                self.setItemData(self.count() - 1, value, Qt.ItemDataRole.ToolTipRole)
            self.addItem(self.empty_label, '')
            if text and text not in [value for _, value in self.options]:
                # Kept as saved; the way forward is adding it to Manager settings.
                shown = text if len(text) <= 36 else '…' + text[-35:]
                self.addItem('Not in Manager settings · ' + shown, text)
                self.setItemData(self.count() - 1, text + '\nAdd it in Manager settings to pick it by name.',
                                 Qt.ItemDataRole.ToolTipRole)
            self.insertSeparator(self.count())
            self.addItem('Add in Manager settings…', self.ADD)
            self.setCurrentIndex(self.findData(text))
        for widget in self.custom_widgets:
            widget.setVisible(False)


class SettingsTask(QRunnable):
    def __init__(self, action, results):
        super().__init__()
        self.action, self.results = action, results
        self.cancelled = Event()

    def run(self):
        try:
            value = self.action(self.cancelled.is_set)
            self.results.put((value, None))
        except Exception as error:
            from .preparation_ui import failure_text
            self.results.put((None, failure_text(error)))


class SettingsDialog(QDialog):
    def __init__(self, project, parent=None, *, actions=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.project, self.controls, self.read_only = project, {}, set()
        self.rows = {}
        self.field_rows, self.forms, self.origins = {}, {}, []
        self.sections, self.page_resets, self.reset_buttons = {}, {}, {}
        self.section_notes = {}
        self.hidden_fields = set()
        # Fields filled from the account chosen in another field; never shown.
        self.derived = set()
        # (page, sub-heading label, field names) for adapter-declared groups.
        self.subheadings = []
        self.initial_values, self.edits, self.resets = {}, {}, {}
        self.origin_labels = {}
        self.problem_labels = {}  # field -> label under it naming a settings problem
        self.setWindowTitle('Project settings')
        self.resize(800, 650)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        scope = QLabel('Settings for: ' + str(getattr(project, 'root', 'selected project')))
        scope.setWordWrap(True)
        layout.addWidget(scope)
        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('Find a setting, tool or destination…')
        self.search.setAccessibleName('Search project settings')
        self.search.setClearButtonEnabled(True)
        self.find = search_shortcut(self, self.search)
        self.search.textChanged.connect(self.filter_fields)
        self.show_origins = QCheckBox('Show value sources')
        self.show_origins.setChecked(True)
        self.show_origins.setToolTip('Show where the project obtained each value.')
        self.show_origins.toggled.connect(self.toggle_origins)
        tools.addWidget(self.search, 1)
        tools.addWidget(self.show_origins)
        layout.addLayout(tools)
        self.search_hint = QLabel('No matching settings. Clear the search or try another word.')
        self.search_hint.hide()
        layout.addWidget(self.search_hint)
        factory = getattr(project, 'settings_navigation', None)
        self.navigation = factory(self) if factory else QSplitter(self)
        if factory:
            self.sidebar, self.stack = self.navigation.sidebar, self.navigation.stack
        else:
            self.sidebar, self.stack = QTreeWidget(), QStackedWidget()
            self.sidebar.setHeaderHidden(True)
            self.navigation.addWidget(self.sidebar)
            self.navigation.addWidget(self.stack)
            self.navigation.setStretchFactor(1, 1)
            self.navigation.setSizes([210, 570])
        self.sidebar.setAccessibleName('Settings categories')
        self.sidebar.setMinimumWidth(170)
        self.sidebar.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.sidebar.currentItemChanged.connect(self.select_section)
        layout.addWidget(self.navigation, 1)
        # Hidden navigation must not leave the remaining labels sharing all the
        # dialog height. Keep the access/loading message together at the top.
        self.empty_space = QWidget()
        layout.addWidget(self.empty_space, 1)
        self.empty_space.hide()
        self.help_text = hint_label('Accounts, test machines and devices shared by every project are in '
                                     'Manager settings; pick them from the list beside each field.')
        layout.addWidget(self.help_text)
        self.buttons = buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        # Project maintenance that acts on these settings: run after this dialog closes, using the saved values.
        self.action_buttons = {}
        for label, (action, tip) in (actions or {}).items():
            button = buttons.addButton(label, QDialogButtonBox.ButtonRole.ResetRole)
            button.setToolTip(tip)
            button.clicked.connect(lambda _=False, action=action: self.run_action(action))
            self.action_buttons[label] = button
        self.status = plain_label('Loading project settings…')
        layout.insertWidget(1, self.status)
        self.retry = style_button(QPushButton('Retry loading settings'), 'primary')
        self.retry.clicked.connect(self.load)
        retry_actions = QHBoxLayout()
        retry_actions.addWidget(self.retry)
        retry_actions.addStretch()
        layout.addLayout(retry_actions)
        style_dialog_buttons(buttons)
        layout.addWidget(buttons)

        self.redact = Redactor(os.environ.get(name) for name in
                              getattr(project, 'secret_environment', ('GH_TOKEN', 'GITHUB_TOKEN', 'FIREBASE_TOKEN')))
        self.results = Queue()
        self.busy, self.dirty, self.saving, self.closed = False, False, False, False
        self.timer = QTimer(self)
        self.timer.setInterval(25)
        self.timer.timeout.connect(self.completed)
        self.load()

    def start(self, action, saving=False):
        self.busy, self.saving = True, saving
        self.navigation.setVisible(True)
        self.empty_space.hide()
        self.help_text.hide()
        self.navigation.setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setEnabled(not saving)
        self.retry.setVisible(False)
        self.status.setText('Saving settings…' if saving else 'Loading project settings… You can cancel while this loads.')
        self.task = SettingsTask(action, self.results)
        self.timer.start()
        QThreadPool.globalInstance().start(self.task)

    def load(self):
        if self.busy:
            return
        project = self.project
        def action(cancelled):
            loader = getattr(project, 'load_settings', None)
            return loader(cancelled=cancelled) if loader else project.settings_view()
        self.start(action)

    def completed(self):
        try:
            value, error = self.results.get_nowait()
        except Empty:
            return
        self.timer.stop()
        self.busy = False
        if self.closed:
            return
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setEnabled(True)
        if error is None and not self.saving:
            try:
                self.render(value)
            except Exception as failure:
                from .preparation_ui import failure_text
                error = failure_text(failure)
        if error is not None:
            self.status.setText(('Settings were not saved. ' if self.saving else 'Could not load settings. ') +
                                self.redact(error) + ' Check the project interpreter, then retry.')
            from .ui_components import show_error
            show_error(self, 'Settings were not saved' if self.saving else 'Settings could not load',
                       self.status.text(), self.redact(getattr(error, 'details', '')))
            self.retry.setVisible(not self.saving)
            self.navigation.setVisible(bool(self.controls))
            self.empty_space.setVisible(not self.controls)
            self.help_text.setVisible(bool(self.controls))
        elif self.saving:
            self.dirty = False
            self.accept()
            return
        else:
            self.help_text.setVisible(bool(self.controls))
            self.status.setText('Changes here apply to this checkout. Use Overrides in Choose work for a single run.'
                                if self.controls.keys() - self.read_only else 'This project exposes no editable settings.')
        self.navigation.setEnabled(True)
        self.saving = False
        self.update_save()

    def update_save(self):
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(self.dirty and not self.busy)
        self.update_action_buttons()

    def update_draft(self):
        self.dirty = bool(self.edits or self.resets)
        if self.resets:
            self.status.setText('Unsaved changes. Save clears the selected checkout overrides and applies your edits.')
        elif self.dirty:
            self.status.setText('Unsaved changes. Save applies them to this checkout.')
        else:
            self.status.setText('Changes here apply to this checkout. Use Overrides in Choose work for a single run.')
        self.update_save()
        self.filter_fields()

    def reject(self):
        if self.closed:
            return
        if self.saving and self.busy:
            return
        if self.dirty and QMessageBox.question(self, 'Discard unsaved settings?',
                'Close without saving your changes?', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.closed = True
        if hasattr(self, 'task'):
            self.task.cancelled.set()
        self.timer.stop()
        self.field_rows.clear()
        self.forms.clear()
        self.origins.clear()
        super().reject()

    def closeEvent(self, event):
        self.reject()
        event.setAccepted(self.closed)

    def render(self, rows):
        if not isinstance(rows, dict):
            raise ValueError('The project returned an invalid settings response.')
        from .credentials import reject_secrets
        reject_secrets(rows)
        if any(not isinstance(entry, dict) or 'value' not in entry for entry in rows.values()):
            raise ValueError('Each settings field must declare a value.')
        self.rows = rows
        self.sidebar.clear()
        while self.stack.count():
            widget = self.stack.widget(0)
            self.stack.removeWidget(widget)
            widget.deleteLater()
        self.controls.clear()
        self.read_only.clear()
        self.field_rows.clear()
        self.forms.clear()
        self.origins.clear()
        self.origin_labels.clear()
        self.problem_labels.clear()
        self.hidden_fields.clear()
        self.subheadings = []
        self.sections.clear()
        self.page_resets.clear()
        self.reset_buttons.clear()
        self.initial_values.clear()
        self.edits.clear()
        self.resets.clear()

        run_fields = {field['id'] for field in getattr(self.project, 'run_fields', ())}
        self.run_field_names = run_fields
        groups = {(intent,): [] for intent in INTENTS}
        groups.update({(*DELIVERY, label): [] for label in DELIVERY_LABELS.values()})
        for name, entry in rows.items():
            if entry.get('display') in ('run', 'hidden'):
                # A per-run preview (next build number) is shown in Choose work, not here;
                # "hidden" rows carry facts another row already explains.
                continue
            group = setting_section(name, entry, run_fields)
            groups.setdefault(group, []).append(name)

        destinations = (getattr(self.project, 'journey_capability', None) or {}).get('destinations', {})
        provider_fields = {delivery_provider(name.partition('.')[0]) for name in rows}
        provider_fields.update(delivery_provider(name.partition('.')[0]) for name in run_fields)
        self.section_notes = {
            (intent,): 'This project has no settings in this section.'
            for intent in INTENTS
            if not groups[(intent,)] and not any(group[0] == intent and len(group) > 1 for group in groups)
        }
        unavailable = {}
        for provider, label in DELIVERY_LABELS.items():
            group = (*DELIVERY, label)
            capability = CAPABILITIES[provider]
            if capability.status != 'implemented':
                unavailable[group] = capability.reason
            elif provider not in destinations and provider not in provider_fields:
                unavailable[group] = 'This project does not support ' + label + ' delivery.'
            elif not groups[group]:
                self.section_notes[group] = 'This project exposes no checkout settings for ' + label + '.'
        self.section_notes.update(unavailable)

        position = {name: index for index, name in enumerate(rows)}

        def order(name):
            value = rows[name].get('order')
            return value if isinstance(value, (int, float)) else 10_000 + position[name]

        for names in groups.values():
            # Which account a service uses comes first; then the adapter's declared order.
            names.sort(key=lambda name: (name not in ACCOUNT_CHOICES, order(name)))
        # Pages whose fields declare an order follow their earliest field; others keep their place.
        built = list(groups)

        def page_key(page):
            declared = [rows[name]['order'] for name in groups[page]
                        if isinstance(rows[name].get('order'), (int, float))]
            return (INTENTS.index(page[0]), len(page) > 1, min(declared) if declared else 10 ** 9, built.index(page))

        groups = {page: groups[page] for page in sorted(groups, key=page_key)}
        if not groups[RUN_DEFAULTS]:
            # Every per-run default sits on its service page; skip an empty page.
            groups.pop(RUN_DEFAULTS)
            self.section_notes.pop(RUN_DEFAULTS, None)
        for group in sorted(groups, key=lambda page: INTENTS.index(page[0])):
            self.add_section(group, groups[group], unavailable=group in unavailable)
        self.add_section_links(groups)
        self.connect_companions()
        self.sidebar.expandAll()
        self.filter_fields()
        style_utilities(self)

    def add_section(self, group, names, *, unavailable=False):
        scroll = resizable_scroll_area()
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(10)
        heading_row = QHBoxLayout()
        heading_row.addWidget(HeadingLabel(group[-1], section=True), 1)
        layout.addLayout(heading_row)
        if group in self.section_notes:
            layout.addWidget(hint_label(self.section_notes[group], italic=False))
        links = QVBoxLayout()
        layout.addLayout(links)
        scroll.setWidget(content)
        index = self.stack.addWidget(scroll)
        item = QTreeWidgetItem([group[-1] + (' · Unavailable' if unavailable else '')])
        item.setData(0, Qt.ItemDataRole.UserRole, index)
        item.setToolTip(0, self.section_notes.get(group, ' → '.join(group)))
        if len(group) == 1:
            self.sidebar.addTopLevelItem(item)
        else:
            self.sections[group[:-1]][0].addChild(item)
        self.sections[group] = item, links

        if len([name for name in names if setting_reset(name, self.rows[name])]) > 1:
            reset = QPushButton('Reset page…')
            reset.setAccessibleName('Reset ' + ' → '.join(group))
            reset.setToolTip('Clear supported checkout overrides on this page.')
            reset.clicked.connect(lambda: self.reset_page(group))
            heading_row.addWidget(reset, alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.page_resets[group] = reset

        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(18)
        form.setHorizontalSpacing(14)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addLayout(form)
        self.forms[group] = form
        heading = None
        for name in names:
            # A "group" names a sub-heading; consecutive fields share it.
            label = self.rows[name].get('group')
            if isinstance(label, str) and label != heading:
                # Smaller than the page title: a quiet caption over related fields.
                sub = QLabel(label.upper())
                sub.setStyleSheet('font-weight: 600; font-size: 11px; letter-spacing: 1px; '
                                  'color: palette(placeholder-text); padding-top: 8px;')
                form.addRow(sub)
                self.subheadings.append((group, sub, []))
            if isinstance(label, str):
                self.subheadings[-1][2].append(name)
            heading = label if isinstance(label, str) else None
            self.add_field(name, group, form)

    def add_section_links(self, groups):
        # The sidebar is the only navigation. A delivery page just says where its per-run choices live.
        for provider, label in DELIVERY_LABELS.items():
            page = (*DELIVERY, label)
            if page in self.sections and any(delivery_provider(name.partition('.')[0]) == provider
                                             and name in self.run_field_names for name in groups.get(page, ())):
                _, notes = self.sections[page]
                notes.addWidget(hint_label('Project defaults. A preset or a single run can override the '
                                           'ones marked in Choose work › Delivery.'))

    def open_section(self, group):
        self.search.clear()
        item, _ = self.sections[group]
        self.sidebar.setCurrentItem(item)
        self.sidebar.scrollToItem(item)
        self.sidebar.setFocus()

    def add_field(self, name, group, form):
        entry = self.rows[name]
        if entry.get('choices'):
            control = QComboBox()
            control.addItems(entry['choices'])
            signal = control.currentTextChanged
        elif entry.get('kind') == 'multiline':
            control = QPlainTextEdit()
            control.setTabChangesFocus(True)
            control.setMinimumHeight(self.fontMetrics().height() * 4 + 16)
            control.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            signal = control.textChanged
        elif entry.get('kind') == 'bool':
            control = QCheckBox()
            signal = control.toggled
        elif entry.get('kind') == 'int':
            control = QSpinBox()
            control.setRange(entry.get('minimum', -2147483648), entry.get('maximum', 2147483647))
            control.setSuffix(entry.get('suffix', ''))
            signal = control.valueChanged
        else:
            control = QLineEdit()
            signal = control.textChanged
        set_control_value(control, entry['value'])
        self.initial_values[name] = control_value(control)

        default_label = name.replace('_', ' ').replace('.', ' · ').capitalize()
        label = entry.get('label', default_label)
        if group == RUN_DEFAULTS and name.partition('.')[0] in DELIVERY_LABELS:
            provider = DELIVERY_LABELS[name.partition('.')[0]]
            if provider.casefold() not in label.casefold():
                label = provider + ' ' + label[0].lower() + label[1:]
        label = {
            'testflight.app_id': 'App Store Connect Apple ID',
            'testflight.bundle_id': 'Apple bundle ID',
            'firebase.app_id': 'Firebase Android App ID',
            'firebase.bundle_id': 'Android package name',
            'github.repository': 'GitHub repository',
            # Account choices: the account lives in Manager settings › Accounts.
            'auth.testflight_reference': 'App Store Connect account',
            'auth.key_reference': 'App Store Connect API key',
            'auth.google_play_reference': 'Google Play account',
            'auth.github_reference': 'GitHub account',
            'auth.github_kind': 'GitHub login method',
            'auth.reference_status': 'App Store Connect file',
            'testflight.enabled': 'Use TestFlight delivery',
            'testflight.external_group': 'External tester group',
            'testflight.locale': 'Testing notes language',
            'firebase.group': 'Tester group',
        }.get(name, label)
        description = entry.get('description', '')
        control.setAccessibleName(label)
        control.setToolTip(description or label)
        if entry.get('read_only'):
            control.setAccessibleDescription('Read only. ' + (description or 'Provided by the project.'))
            self.read_only.add(name)
            if isinstance(control, (QLineEdit, QPlainTextEdit)):
                control.setReadOnly(True)
            else:
                control.setEnabled(False)
        if isinstance(control, QLineEdit) and isinstance(entry.get('placeholder'), str):
            # What a blank value means, e.g. "Automatic · first available iPhone".
            control.setPlaceholderText(entry['placeholder'])
        self.controls[name] = control
        signal.connect(lambda *_, field=name: self.field_edited(field))

        row = QVBoxLayout()
        row.setSpacing(4)
        input_row = QHBoxLayout()
        shared = self.shared_picker(name, entry, control, label)
        if shared is not None:
            input_row.addWidget(shared, 1)
        input_row.addWidget(control, 1)
        custom = [control]
        if entry.get('kind') in ('reference', 'protected-file', 'directory') and name not in self.read_only:
            browse = QPushButton('Locate…')
            browse.setAccessibleName('Locate ' + label)
            browse.clicked.connect(lambda: self.locate(control, entry['kind']))
            input_row.addWidget(browse)
            custom.append(browse)
        if shared is not None:
            shared.attach(custom)
        help_entry = setting_help(name)
        if help_entry:
            help_button = QPushButton('Help')
            help_button.setAccessibleName('Help for ' + label)
            help_button.clicked.connect(lambda: self.open_help(label, help_entry))
            input_row.addWidget(help_button)
        row.addLayout(input_row)
        if description and description != label:
            row.addWidget(hint_label(description))
        meta = QHBoxLayout()
        meta.setSpacing(8)
        origin = hint_label('', italic=False)
        self.origins.append(origin)
        self.origin_labels[name] = origin
        meta.addWidget(origin, 1)
        if setting_reset(name, entry):
            reset = QPushButton('Reset')
            reset.setFlat(True)
            reset.clicked.connect(lambda: self.toggle_reset(name))
            self.reset_buttons[name] = reset, label
            meta.addWidget(reset, alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addLayout(meta)
        if name in PAIR_FIELDS:
            # Shown when this field and its partner name two different API keys.
            problem = plain_label('')
            problem.setWordWrap(True)
            problem.setStyleSheet('color: #d0453b;')
            problem.setVisible(False)
            self.problem_labels[name] = problem
            row.addWidget(problem)

        heading = plain_label(label)
        # One label column width on every page keeps fields lined up as you move between pages.
        heading.setFixedWidth(max(170, self.fontMetrics().horizontalAdvance('M') * 14))
        heading.setToolTip(description)
        heading.setBuddy(control)
        form.addRow(heading, row)
        search_text = ' '.join((name, *group, label, entry.get('section', ''), description,
                                help_entry.text if help_entry else '')).casefold()
        self.field_rows[name] = group, heading, search_text
        self.update_field(name)

    def connect_companions(self):
        from .shared_resources import SHARED_COMPANIONS
        self.derived = set()
        for name, companions in SHARED_COMPANIONS.items():
            control = self.controls.get(name)
            if control is None or name in self.read_only or not isinstance(control, QLineEdit):
                continue
            fields = {field: attribute for field, attribute in companions.items()
                      if field in self.controls and field not in self.read_only}
            self.derived.update(fields)
            control.textChanged.connect(lambda _text, name=name, fields=fields: self.fill_companions(name, fields))

    def fill_companions(self, name, fields):
        """Copy the chosen account's attributes; no account selects each field's first choice."""
        from .shared_resources import companion_values, shared_source
        chosen = self.controls[name].text().strip()
        found = companion_values(self.shared_values(), shared_source(name, self.rows.get(name)), chosen, fields)
        for field in fields:
            control = self.controls[field]
            if field in found:
                if control_value(control) != found[field]:
                    set_control_value(control, found[field])
                    self.field_edited(field)
            elif not chosen and isinstance(control, QComboBox) and control.count():
                control.setCurrentIndex(0)

    def shared_values(self):
        if getattr(self, '_shared_values', None) is None:
            from .settings import SettingsStore
            directory = getattr(getattr(self.project, 'registry', None), 'directory', None)
            try:
                self._shared_values = SettingsStore(directory).read() if directory else {}
            except (OSError, ValueError, RuntimeError):
                self._shared_values = {}
        return self._shared_values

    def shared_picker(self, name, entry, control, label):
        """A dropdown of the Manager's accounts or test machines that stands in for the raw value."""
        from .shared_resources import choices, shared_source
        source = shared_source(name, entry)
        if not source or name in self.read_only or not isinstance(control, QLineEdit):
            return None
        empty = ('Automatic · detect the Manager’s own machine' if source[0] == 'machines' else 'Not set')
        return SharedPicker(control, source, choices(self.shared_values(), source), empty, label,
                            self.add_shared_entry)

    def add_shared_entry(self, picker):
        from .application_settings_ui import ApplicationSettingsDialog
        from .shared_resources import choices
        before = {value for _, value in picker.options}
        directory = getattr(getattr(self.project, 'registry', None), 'directory', None)
        dialog = ApplicationSettingsDialog(self.project, self, directory=directory,
                                           page='Accounts' if picker.source[0] == 'accounts' else 'Test machines')
        dialog.exec()
        # Pages save as you add entries, so refresh even when the dialog was closed with Cancel.
        self._shared_values = None
        for other in self.findChildren(SharedPicker):
            other.set_options(choices(self.shared_values(), other.source))
        added = [value for _, value in picker.options if value not in before]
        if len(added) == 1:
            picker.control.setText(added[0])

    def open_help(self, label, help_entry):
        dialog = QDialog(self)
        dialog.setWindowTitle('Help for ' + label)
        dialog.resize(490, 230)
        layout = QVBoxLayout(dialog)
        layout.addWidget(HeadingLabel(label, section=True))
        layout.addWidget(plain_label(help_entry.text))
        status = plain_label('')
        status.hide()

        def open_source():
            if not QDesktopServices.openUrl(QUrl(help_entry.url)):
                status.setText('Could not open the provider documentation in your browser.')
                status.show()

        source = QPushButton(help_entry.source + ' ↗')
        source.clicked.connect(open_source)
        layout.addWidget(source, alignment=Qt.AlignmentFlag.AlignLeft)
        guide = QPushButton('Manager delivery setup guide…')
        guide.clicked.connect(lambda: self.open_setup_guide(dialog, help_entry.topic))
        layout.addWidget(guide, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(status)
        layout.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        style_dialog_buttons(buttons)
        layout.addWidget(buttons)
        style_utilities(dialog)
        buttons.button(QDialogButtonBox.StandardButton.Close).setFocus()
        dialog.exec()
        dialog.deleteLater()

    def open_setup_guide(self, parent, topic):
        from commonUtils.ui.markdown import MarkdownViewer
        dialog = QDialog(parent)
        dialog.setWindowTitle('Delivery setup guide')
        dialog.resize(720, 570)
        layout = QVBoxLayout(dialog)
        viewer = MarkdownViewer(parent=dialog)
        path = Path(__file__).resolve().parents[2] / 'docs/user/delivery-setup.md'
        viewer.open_document(path, fragment=topic)
        layout.addWidget(viewer)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        style_dialog_buttons(buttons)
        layout.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()

    def field_edited(self, name):
        if name in self.read_only:
            return
        self.resets.pop(name, None)
        value = control_value(self.controls[name])
        if value == self.initial_values[name]:
            self.edits.pop(name, None)
        else:
            self.edits[name] = value
        self.update_field(name)
        self.update_draft()

    def update_field(self, name):
        entry = self.rows[name]
        source = entry.get('origin', '')
        pending = name in self.resets
        if pending:
            reset = setting_reset(name, entry)
            text = 'After save · Source: ' + reset['origin']
        elif name in self.edits:
            text = 'Unsaved checkout edit'
            if source:
                text += ' · Current source: ' + source
        else:
            text = 'Source: ' + source if source else ''
        origin = self.origin_labels[name]
        origin.setText(text)
        shown = name not in self.hidden_fields
        origin.setVisible(bool(text) and self.show_origins.isChecked() and shown)
        if name in self.reset_buttons:
            button, label = self.reset_buttons[name]
            button.setText('Undo reset' if pending else 'Reset')
            button.setAccessibleName(button.text() + ' ' + label)
            button.setToolTip('Restore the value shown before reset.' if pending else
                              'Clear the checkout override and preview the inherited value.')
            # Only offer Reset where there is something to reset.
            available = pending or self.can_reset(name)
            button.setEnabled(available)
            button.setVisible(available and shown)
        if pending and source:
            origin.setToolTip('Current source: ' + source)
        else:
            origin.setToolTip('')
        if name in PAIR_FIELDS:
            self.update_key_pair()

    def current_value(self, name):
        """What a field will hold after save: its edit, else its saved or inherited value."""
        if name in self.resets:
            return (setting_reset(name, self.rows[name]) or {}).get('value', '')
        if name in self.edits:
            return self.edits[name]
        return self.rows.get(name, {}).get('value', '')

    def update_key_pair(self):
        """Name a key file and account file that belong to two different App Store Connect keys."""
        shown = self.problem_labels.get(KEY_FIELD) or self.problem_labels.get(REFERENCE_FIELD)
        text = key_pair_problem(self.current_value(REFERENCE_FIELD) if REFERENCE_FIELD in self.rows else '',
                                self.current_value(KEY_FIELD) if KEY_FIELD in self.rows else '') if shown else ''
        for name, label in self.problem_labels.items():  # under the key field when it is shown, once
            label.setText(text if label is shown else '')
            label.setVisible(bool(text) and label is shown and name not in self.hidden_fields)

    def can_reset(self, name):
        reset = setting_reset(name, self.rows[name])
        return reset is not None and name not in self.resets and (reset['overridden'] or name in self.edits)

    def stage_reset(self, name):
        if not self.can_reset(name):
            return
        reset = setting_reset(name, self.rows[name])
        if reset['overridden']:
            self.resets[name] = control_value(self.controls[name])
        self.edits.pop(name, None)
        set_control_value(self.controls[name], reset['value'])
        self.update_field(name)

    def toggle_reset(self, name):
        if name in self.resets:
            set_control_value(self.controls[name], self.resets.pop(name))
            self.field_edited(name)
        else:
            self.stage_reset(name)
            self.update_draft()

    def reset_page(self, group):
        names = [name for name, (page, _, _) in self.field_rows.items()
                 if page == group and self.can_reset(name)]
        if not names or self.search.text().strip():
            return
        labels = '\n'.join('• ' + self.reset_buttons[name][1] for name in names)
        result = QMessageBox.question(
            self, 'Reset ' + group[-1] + '?',
            'Stage resets for these fields. Save clears their saved checkout overrides '
            'and each field uses its inherited value.\n\n' + labels,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if result == QMessageBox.StandardButton.Yes:
            for name in names:
                self.stage_reset(name)
            self.update_draft()

    def toggle_origins(self, visible):
        for name, label in self.origin_labels.items():
            label.setVisible(visible and bool(label.text()) and name not in self.hidden_fields)

    def filter_fields(self, *_):
        words = self.search.text().strip().casefold().split()
        notes = {group for group, note in self.section_notes.items()
                 if all(word in ' '.join((*group, note, self.sections[group][0].text(0))).casefold()
                        for word in words)}
        groups = set()
        for name, (group, heading, search_text) in self.field_rows.items():
            dependencies = self.rows[name].get('visible_when', {})
            visible = name not in self.derived and all(word in search_text for word in words) and all(
                key in self.controls and control_value(self.controls[key]) == expected
                for key, expected in dependencies.items())
            self.forms[group].setRowVisible(heading, visible)
            (self.hidden_fields.discard if visible else self.hidden_fields.add)(name)
            if visible:
                groups.add(group)

        for page, sub, names in self.subheadings:
            self.forms[page].setRowVisible(sub, any(name not in self.hidden_fields and name not in self.derived
                                                    for name in names))
        matches = groups | notes
        if not words:
            matches.update((intent,) for intent in INTENTS)
        for group, (item, _) in self.sections.items():
            item.setHidden(not any(match[:len(group)] == group for match in matches))
            if words and not item.isHidden():
                item.setExpanded(True)
        first = next((item for group, (item, _) in self.sections.items() if group in (groups or notes)), None)
        selected = self.sidebar.currentItem()
        if first is not None and (selected is None or selected.isHidden() or
                (words and selected.childCount())):
            self.sidebar.setCurrentItem(first)
        for group, reset in self.page_resets.items():
            reset.setEnabled(not words and any(
                self.can_reset(name) for name, (page, _, _) in self.field_rows.items() if page == group))
            reset.setVisible(reset.isEnabled())
        self.stack.setVisible(bool(matches))
        self.search_hint.setVisible(bool(words) and not matches)
        self.toggle_origins(self.show_origins.isChecked())
        for name in self.reset_buttons:
            self.update_field(name)
        # Showing a form row shows every widget in it, so the key-pair line is decided again.
        self.update_key_pair()
        for picker in self.findChildren(SharedPicker):
            picker.sync()

    def select_section(self, item, previous):
        if item is None:
            return
        group = next((key for key, (row, _) in self.sections.items() if row is item), None)
        # A heading with no fields of its own opens its first page instead of a page of shortcuts.
        if (item.childCount() and group is not None and group not in self.section_notes
                and not any(self.field_rows.get(name, (None,))[0] == group for name in self.rows)):
            self.sidebar.setCurrentItem(item.child(0))
            return
        self.stack.setCurrentIndex(item.data(0, Qt.ItemDataRole.UserRole))

    def locate(self, control, kind):
        if kind == 'directory':
            path = QFileDialog.getExistingDirectory(self, 'Locate tool/runtime directory', control.text())
        else:
            path, _ = QFileDialog.getOpenFileName(self, 'Locate existing credential or tool file', control.text())
        if path:
            control.setText(path)

    def change_version(self):
        value, accepted = QInputDialog.getText(self, 'Change tracked app version',
            'App version (this edits tracked project metadata and requires a commit):')
        if not accepted:
            return
        if QMessageBox.question(self, 'Edit tracked source?', 'Change the source app version to ' + value + '?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.project.set_app_version(value)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Version not changed', str(error))

    def run_action(self, action):
        if self.busy or self.dirty:
            return
        self.reject()
        QTimer.singleShot(0, action)

    def update_action_buttons(self):
        for button in self.action_buttons.values():
            button.setEnabled(not self.busy and not self.dirty)
            button.setStatusTip('' if not self.dirty else 'Save or cancel your changes first.')

    def save(self):
        if self.busy or not self.dirty:
            return
        values, resets = dict(self.edits), tuple(self.resets)
        from .credentials import validate_settings_changes
        try:
            validate_settings_changes(self.rows, values, getattr(self.project, 'root', None))
            validate_settings_resets(self.rows, values, resets)
        except ValueError as error:
            self.status.setText(str(error))
            return
        project = self.project

        def action(cancelled):
            options = {'resets': resets} if resets else {}
            saver = getattr(project, 'store_settings', None)
            if saver:
                return saver(values, cancelled=cancelled, **options)
            return project.save_settings(values, **options)

        self.start(action, saving=True)
