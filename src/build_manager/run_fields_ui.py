# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Inputs for this run, initialized asynchronously from project defaults."""
from queue import Queue,Empty
from threading import Event
from PySide6.QtCore import QRunnable,QThreadPool,QTimer,Signal,QEvent,Qt
from PySide6.QtWidgets import QWidget,QFormLayout,QLabel,QLineEdit,QPlainTextEdit,QComboBox,QCheckBox


class RunChoice(QComboBox):
    textChanged = Signal(str)

    def __init__(self, row):
        super().__init__()
        for key, label in row['options'].items():self.addItem(label, key)
        self.setCurrentIndex(self.findData(row['default']))
        self.currentIndexChanged.connect(lambda _: self.textChanged.emit(self.text()))

    def text(self):return self.currentData()

    def setText(self, value):
        index = self.findData(value)
        if index >= 0:self.setCurrentIndex(index)

    def setPlaceholderText(self, value):self.setToolTip(value)


class RunSwitch(QCheckBox):
    """An on/off input. Its caption says why it is greyed out; ``text`` is its value, as for other inputs."""
    textChanged = Signal(str)

    def __init__(self, row):
        super().__init__()
        self.setChecked(row['default'] == 'on')
        self.toggled.connect(lambda _: self.textChanged.emit(self.text()))

    def text(self):return 'on' if self.isChecked() else 'off'

    def setText(self, value):
        if value in ('on', 'off'):self.setChecked(value == 'on')

    def set_reason(self, reason):
        self.setEnabled(not reason)
        super().setText(reason)
        self.setAccessibleDescription(reason or self.toolTip())

    def setPlaceholderText(self, value):self.setToolTip(value)


class GroupChoice(QComboBox):
    """A tester group picked by name from the Manager's account settings."""
    textChanged = Signal(str)

    def __init__(self, groups):
        super().__init__()
        for group in groups:self.addItem(group, group)
        self.setToolTip('Tester groups come from Manager settings › Accounts.')
        self.currentIndexChanged.connect(lambda _: self.textChanged.emit(self.text()))

    def text(self):return self.currentData() or ''

    def setText(self, value):
        value = str(value or '').strip()
        if value and self.findData(value) < 0:
            # A saved group the account does not list yet stays selectable.
            self.addItem(value + ' · not in Manager settings', value)
        index = self.findData(value)
        if index >= 0:self.setCurrentIndex(index)

    def setPlaceholderText(self, value):pass


class ReadDefaults(QRunnable):
    def __init__(self, project, results, cancelled):
        super().__init__();self.project,self.results,self.cancelled=project,results,cancelled
    def run(self):
        try:self.results.put((self.project.run_defaults(cancelled=self.cancelled.is_set),None))
        except Exception as error:self.results.put(({},str(error)))


class ReadChoices(QRunnable):
    def __init__(self, project, results, cancelled):
        super().__init__(); self.project, self.results, self.cancelled = project, results, cancelled
    def run(self):
        try:self.results.put((self.project.run_choices(cancelled=self.cancelled.is_set), None))
        except Exception as error:self.results.put(({}, str(error)))


class RunFieldsView(QWidget):
    defaults_loaded = Signal()
    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.fields=getattr(project,'run_fields',[])
        self.controls,self.labels,self.edited={},{},set()
        self.defaults = {}
        self.destination_forms, self.field_forms, self.active_fields = {}, {}, set()
        self.rows = {row['id']: row for row in self.fields}
        # Destination settings still at their project default fold into one line.
        self.summary_buttons, self.expanded_forms, self.pinned = {}, set(), set()
        # Values a preset restored count as saved settings, like project defaults.
        self.baseline = {}
        self.workflow_form = None
        self.form=QFormLayout(self)
        self.form.setContentsMargins(0,0,0,0)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.status=QLabel('Run choices are remembered on this computer. Project defaults stay unchanged.')
        self.status.setWordWrap(True);self.form.addRow(self.status)
        self.status.setStyleSheet('color: palette(placeholder-text); font-style: italic;')
        from .recipient_ui import RecipientPicker
        groups = self.tester_groups(project)
        for row in self.fields:
            field=(RunSwitch(row) if row.get('kind') == 'switch' else
                   RunChoice(row) if row.get('kind') == 'choice' else
                   GroupChoice(groups[row['id']]) if row['id'] in groups else RecipientPicker(
                single_recipient=row.get('single_recipient', False)) if row.get('kind') == 'multiselect' else
                   QPlainTextEdit() if row.get('kind')=='multiline' else QLineEdit())
            if isinstance(field, RecipientPicker):
                field.reload_requested.connect(self.reload_choices)
            if isinstance(field,QPlainTextEdit):
                field.installEventFilter(self)
                self.size_notes(field)
            field.setAccessibleName(row['label'])
            field.setProperty('runField',row['id'])
            field.setPlaceholderText(row.get('description','Uses the saved default unless you change it for this run.'))
            field.textChanged.connect(self.mark_edited)
            label=QLabel(row['label']);label.setWordWrap(True)
            self.form.addRow(label,field)
            self.controls[row['id']],self.labels[row['id']]=field,label
            self.field_forms[row['id']] = self.form
        self.results=Queue();self.cancelled=Event();self.timer=QTimer(self)
        self.timer.setInterval(50);self.timer.timeout.connect(self.loaded)
        if self.fields and hasattr(project,'run_defaults'):
            self.timer.start();QThreadPool.globalInstance().start(ReadDefaults(project,self.results,self.cancelled))
        self.project = project
        self.choice_results = Queue(); self.choice_timer = QTimer(self)
        self.choice_timer.setInterval(50); self.choice_timer.timeout.connect(self.choices_loaded)
        if any(row.get('kind') == 'multiselect' for row in self.fields):
            self.reload_choices()
        self.setVisible(False)

    def tester_groups(self, project):
        """Group choices for text fields fed by Manager account groups."""
        from .shared_resources import choices, shared_source
        sources = {row['id']: shared_source(row['id'], row) for row in self.fields
                   if row.get('kind', 'text') == 'text'}
        sources = {name: source for name, source in sources.items() if source and source[2] == 'groups'}
        if not sources:
            return {}
        values = {}
        directory = getattr(getattr(project, 'registry', None), 'directory', None)
        if directory is not None:
            from .settings import SettingsStore
            try:values = SettingsStore(directory).read()
            except (OSError, ValueError, RuntimeError):values = {}
        return {name: [value for _, value in choices(values, source)] for name, source in sources.items()}

    @staticmethod
    def size_notes(field):
        field.setFixedHeight(max(95, field.fontMetrics().lineSpacing() * 3
            + 2 * field.frameWidth() + int(field.document().documentMargin() * 2)))

    def eventFilter(self, watched, event):
        if isinstance(watched, QPlainTextEdit) and event.type() == QEvent.Type.FontChange:
            self.size_notes(watched)
        return super().eventFilter(watched, event)

    def reload_choices(self):
        if self.choice_timer.isActive():return
        if not hasattr(self.project, 'run_choices'):
            self.choice_results.put(({}, None)); self.choices_loaded(); return
        self.choice_timer.start()
        QThreadPool.globalInstance().start(ReadChoices(self.project, self.choice_results, self.cancelled))

    def choices_loaded(self):
        try:rows,error = self.choice_results.get_nowait()
        except Empty:return
        self.choice_timer.stop()
        if self.cancelled.is_set():return
        from .recipient_ui import RecipientPicker
        from .run_fields import parse_multiselect_ids
        for name, field in self.controls.items():
            if not isinstance(field, RecipientPicker):continue
            choices = rows.get(name, []) if isinstance(rows, dict) else []
            valid = isinstance(choices, list)
            try:
                if not valid or any(not isinstance(row, dict) or not isinstance(row.get('label'), str) for row in choices):
                    raise ValueError('Invalid recipient list.')
                import json
                ids = [row.get('id') for row in choices]
                for key in ids:
                    parse_multiselect_ids(json.dumps([key]))
                if len(set(ids)) != len(ids):
                    raise ValueError('Duplicate recipient ID.')
                field.set_choices(choices)
            except ValueError:
                error = 'The project returned an invalid saved device list.'
            if error:
                field.note.setText('Saved devices could not be loaded. Reload or enter an already paired, connected device ID.')
                from .redaction import Redactor
                field.note.setToolTip(Redactor()(error))
        self.refresh_summaries()
        self.defaults_loaded.emit()

    def mark_edited(self):
        self.edited.add(self.sender().property('runField'))
        self.update_enabled()
        self.refresh_summaries()

    def update_enabled(self):
        """Grey out inputs that have no effect now. They stay visible and keep their value."""
        from .run_fields import disabled_reason
        values = {name: self.value(name) for name in self.controls}
        for name, field in self.controls.items():
            row = self.rows[name]
            if 'enabled_when' not in row and 'unavailable' not in row:
                continue
            reason = disabled_reason(self.fields, row, values)
            self.labels[name].setEnabled(not reason)
            if isinstance(field, RunSwitch):
                field.set_reason(reason)
            else:
                field.setEnabled(not reason)

    def value(self, name):
        field = self.controls[name]
        return field.toPlainText() if isinstance(field, QPlainTextEdit) else field.text()

    def at_default(self, name):
        """Whether a destination setting still holds its project default.

        Free text written per run (tester notes) never folds away, and an
        empty required selection stays visible so it can be completed.
        """
        row, field = self.rows[name], self.controls[name]
        if isinstance(field, QPlainTextEdit) or row.get('workflow_option'):
            return False
        default = str(self.baseline.get(name, self.defaults.get(name, row.get('default', ''))) or '')
        value = self.value(name)
        if row.get('kind') == 'multiselect':
            from .run_fields import parse_multiselect_ids
            try:
                chosen, saved = parse_multiselect_ids(value), parse_multiselect_ids(default or '[]')
            except ValueError:
                return False
            return bool(chosen) and set(chosen) == set(saved)
        return value.strip() == default.strip()

    def summary_value(self, name):
        row, field = self.rows[name], self.controls[name]
        if isinstance(field, (RunChoice, GroupChoice)):
            return field.text() if isinstance(field, GroupChoice) else field.currentText()
        if row.get('kind') == 'multiselect':
            from .run_fields import parse_multiselect_ids
            chosen = parse_multiselect_ids(field.text())
            labels = {choice['id']: choice['label'] for choice in field.choices()}
            names = [labels.get(key, key) for key in chosen]
            return ', '.join(names) if len(names) <= 2 else f'{len(names)} devices'
        value = self.value(name).strip()
        if not value:
            return ''
        if value[:1] in '{[':
            return row['label']  # Structured overrides read poorly inline.
        return value if len(value) <= 32 else value[:31] + '…'

    def summary_button(self, form):
        button = self.summary_buttons.get(id(form))
        if button is None:
            # A wrapping line with a link: long values must not widen the page.
            button = QLabel()
            button.setWordWrap(True)
            button.setTextFormat(Qt.TextFormat.RichText)
            button.setAccessibleName('Saved destination settings')
            button.setStyleSheet('color: palette(placeholder-text);')
            button.linkActivated.connect(lambda _link, form=form: self.toggle_defaults(form))
            form.insertRow(0, button)
            self.summary_buttons[id(form)] = button
        return button

    def toggle_defaults(self, form):
        self.expanded_forms.symmetric_difference_update({id(form)})
        self.refresh_summaries()

    def reveal(self, name):
        """Show a field even when it is folded into its destination's defaults."""
        form = self.field_forms.get(name)
        if form is not None and form is not self.form and form is not self.workflow_form:
            self.expanded_forms.add(id(form))
            self.refresh_summaries()

    def refresh_summaries(self):
        forms = {}
        for name in self.active_fields:
            form = self.field_forms[name]
            if form is not self.form and form is not self.workflow_form:
                forms.setdefault(id(form), (form, []))[1].append(name)
        for key, button in self.summary_buttons.items():
            if key not in forms:
                button.hide()
        for key, (form, names) in forms.items():
            # A field shown because it differed stays put while someone edits it.
            self.pinned.update(name for name in names if not self.at_default(name))
            folded = [name for name in names if name not in self.pinned and self.at_default(name)]
            expanded = key in self.expanded_forms
            for name in names:
                form.setRowVisible(self.labels[name], expanded or name not in folded)
            if not folded:
                if key in self.summary_buttons:
                    self.summary_buttons[key].hide()
                continue
            button = self.summary_button(form)
            values = [value for value in (self.summary_value(name) for name in folded) if value]
            from html import escape
            button.setText('<a href="toggle">Hide saved settings</a>' if expanded else
                           'Saved settings · ' + escape(' · '.join(values) or 'unchanged') + ' · <a href="toggle">Change…</a>')
            button.setToolTip('\n'.join(self.rows[name]['label'] + ': ' + (self.summary_value(name) or 'not set')
                                         for name in folded))
            form.setRowVisible(button, True)
            button.show()

    def loaded(self):
        try:values,error=self.results.get_nowait()
        except Empty:return
        self.timer.stop()
        if self.cancelled.is_set():return
        if error:
            self.status.setText('Saved defaults could not be loaded. You can enter values for this run or check Project settings.')
            self.setVisible(bool(self.active_fields))
            return
        self.defaults = dict(values)
        for name,value in values.items():
            if name in self.controls and name not in self.edited:
                field=self.controls[name];field.blockSignals(True)
                field.setPlainText(str(value)) if isinstance(field,QPlainTextEdit) else field.setText(str(value))
                field.blockSignals(False)
        self.update_enabled()
        self.refresh_summaries()
        self.defaults_loaded.emit()

    def set_destination_forms(self, forms):
        self.destination_forms = forms

    def set_workflow_form(self, form):
        self.workflow_form = form

    def update_context(self, goal, destinations, operation):
        visible=False
        self.pinned.clear()
        self.active_fields.clear()
        for row in self.fields:
            active=(row.get('workflow_option', False)
                    or goal=='deliver' and bool(set(row.get('destinations',[])) & set(destinations))
                    or goal in {'advanced', 'build'} and operation in row.get('operations',[]))
            name = row['id']
            destination = row.get('destinations', [])
            target = (self.destination_forms.get(destination[0], self.form)
                      if goal == 'deliver' and len(destination) == 1 else self.form)
            if row.get('workflow_option') and self.workflow_form is not None and goal != 'advanced':
                target = self.workflow_form
            if self.field_forms[name] is not target:
                self.field_forms[name].takeRow(self.labels[name])
                target.addRow(self.labels[name], self.controls[name])
                self.field_forms[name] = target
                # Destination forms put labels above fields; wrapping there only
                # breaks short labels like "Firebase recipient / group" in two.
                self.labels[name].setWordWrap(target is self.form)
            target.setRowVisible(self.labels[name], active)
            if active:
                self.active_fields.add(name)
            visible = visible or (active and target is self.form)
        self.update_enabled()
        self.refresh_summaries()
        self.setVisible(visible or (bool(self.active_fields) and 'could not be loaded' in self.status.text()))
        self.updateGeometry()

    def restore(self, values):
        from .run_fields import parse_multiselect_ids, validate_overrides
        # Ignore fields removed by a newer project descriptor.
        values = {name: value for name, value in values.items() if name in self.controls}
        # A preset saved before an option existed uses its declared default;
        # it must not inherit the previous preset's debug-only override.
        for row in self.fields:
            name = row['id']
            if row.get('workflow_option'):
                values.setdefault(name, row.get('default', ''))
            if row.get('single_recipient') and name in values and len(parse_multiselect_ids(values[name])) > 1:
                # An older picker could save several IDs. Require an explicit new choice.
                values[name] = '[]'
        validate_overrides(self.fields, values)
        self.baseline = dict(values)
        for name, value in values.items():
            self.edited.add(name)  # Pending defaults must not overwrite restored choices.
            field = self.controls[name]
            field.setPlainText(value) if isinstance(field, QPlainTextEdit) else field.setText(value)
        self.update_enabled()

    def saved_values(self):
        return {name: field.toPlainText() if isinstance(field, QPlainTextEdit) else field.text()
                for name, field in self.controls.items() if name in self.edited}

    def values(self):
        result={}
        for name,field in self.controls.items():
            if name not in self.active_fields:continue
            value=field.toPlainText() if isinstance(field,QPlainTextEdit) else field.text()
            if value.strip() or name in self.edited:result[name]=value
        return result

    def missing_selection(self):
        row = self.missing_selection_field()
        return 'Choose at least one recipient for ' + row['label'] + '.' if row else ''

    def missing_selection_field(self):
        from .run_fields import parse_multiselect_ids
        for row in self.fields:
            if row['id'] in self.active_fields and row.get('kind') == 'multiselect':
                if not parse_multiselect_ids(self.controls[row['id']].text()):
                    return row
        return None

    def stop(self):
        self.cancelled.set();self.timer.stop();self.choice_timer.stop()
