# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Editable workflow intent beside a non-executable, live dependency sketch."""
from PySide6.QtCore import Qt, QEvent
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QSpinBox, QToolButton, QVBoxLayout, QWidget, QTabWidget, QTableWidget, QHeaderView, QAbstractItemView, QButtonGroup, QStyle)
from commonUtils.ui.pyside import resizable_scroll_area
from .ui_components import SelectionSummary, ActionStrip, style_tabs, AdaptiveSplitter
from .configuration_delivery_ui import DeliveryOptionsView, delivery_tab_label


def mark_unavailable_operations(combo, project):
    """Flag command operations whose executables are missing, without hiding them."""
    descriptor, root = getattr(project, 'descriptor', None), getattr(project, 'root', None)
    if not isinstance(descriptor, dict) or 'commands' not in descriptor or root is None:
        return
    from .onboarding import operation_readiness
    try:
        states = operation_readiness(root, descriptor)
    except (OSError, KeyError, TypeError, ValueError):
        return
    for index in range(combo.count()):
        row = states.get(combo.itemText(index))
        if row and not row['ready']:
            combo.setItemData(index, 'Cannot run on this Mac: missing ' + ', '.join(row['missing']),
                              Qt.ItemDataRole.ToolTipRole)


class ConfigurationSection(QWidget):
    def __init__(self, label, *, expanded=True):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.toggle = QToolButton()
        self.toggle.setText(label)
        self.toggle.setAccessibleName(label + ' settings section')
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setCheckable(True)
        self.content = QWidget()
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.toggle)
        layout.addWidget(self.content)
        self.toggle.toggled.connect(self.expand)
        self.toggle.setChecked(expanded)
        self.expand(expanded)

    def expand(self, expanded):
        self.content.setVisible(expanded)
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)

    def reveal(self):
        self.toggle.setChecked(True)


class CurrentPageTabs(QTabWidget):
    """Measure only the visible page.

    QTabWidget reserves its tallest page's height. Inside the editor's scroll
    area a short Source page would otherwise scroll through Delivery's space.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(lambda _: self.updateGeometry())

    def _measure(self, minimum):
        page = self.currentWidget()
        # The bar scrolls its tabs, so its minimum width stays small with large text.
        size = self.tabBar().minimumSizeHint() if minimum else self.tabBar().sizeHint()
        if page is not None:
            hint = page.minimumSizeHint() if minimum else page.sizeHint()
            size.setWidth(max(size.width(), hint.width()))
            size.setHeight(size.height() + hint.height())
        return size

    def sizeHint(self):
        return self._measure(False)

    def minimumSizeHint(self):
        return self._measure(True)

    def heightForWidth(self, width):
        page = self.currentWidget()
        if page is None:
            return self.tabBar().sizeHint().height()
        height = page.heightForWidth(width) if page.hasHeightForWidth() else -1
        return self.tabBar().sizeHint().height() + (height if height >= 0 else page.sizeHint().height())


class _StretchLast:
    """A page layout whose added widgets stay above its trailing stretch."""

    def __init__(self, layout):
        self.layout = layout

    def addWidget(self, widget, *args, **kwargs):
        self.layout.insertWidget(self.layout.count() - 1, widget, *args, **kwargs)

    def addLayout(self, layout, *args, **kwargs):
        self.layout.insertLayout(self.layout.count() - 1, layout, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.layout, name)


class ConfigurationView(QWidget):
    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        self.body_layout = QVBoxLayout(self)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(12)
        from .workflow_ui import WorkflowGraphView
        self.proposed_flow = WorkflowGraphView()
        self.proposed_flow.scroll.readable_scale = .75
        self.proposed_flow.phase_selected.connect(self.open_proposed_card)
        preview = QWidget()
        preview_layout = QVBoxLayout(preview)
        preview_layout.setContentsMargins(4, 0, 0, 0)
        self.proposed_flow.overview_heading.setText('Workflow overview')
        self.proposed_flow.overview_heading.show()
        preview_layout.addWidget(self.proposed_flow, 1)
        self.splitter = AdaptiveSplitter(sizes=(420, 580))
        self.editor_pane = QWidget()
        self.editor_layout = QVBoxLayout(self.editor_pane)
        self.editor_layout.setContentsMargins(0, 0, 0, 0)
        self.splitter.addWidget(self.editor_pane)
        self.splitter.addWidget(preview)
        self.splitter.setSizes([420, 580])
        self.splitter.setStretchFactor(0, 42)
        self.splitter.setStretchFactor(1, 58)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setMinimumHeight(240)
        self.body_layout.addWidget(self.splitter, 1)
        self.current_proposal = None
        self.last_opened_section = ''
        self.sections = {}
        guidance = QLabel('Choose your settings, then review the plan before starting.')
        guidance.setWordWrap(True)
        guidance.hide()
        self.goal = QComboBox(self)
        self.goal.setAccessibleName('Work type')
        self.preset = QComboBox(self)
        self.preset.setAccessibleName('Run preset')
        self.preset.setMinimumContentsLength(10)
        self.preset.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.preset.addItem('Custom run')
        self.preset_menu = QToolButton(self)
        self.preset_menu.setText('⋯')
        self.preset_menu.setAccessibleName('Run preset actions')
        self.preset_menu.hide()
        preset_row = QHBoxLayout()
        preset_label = QLabel('&Preset')
        preset_label.setBuddy(self.preset)
        preset_row.addWidget(preset_label)
        preset_row.addWidget(self.preset, 1)
        preset_row.addWidget(self.preset_menu)
        self.editor_layout.insertLayout(0, preset_row)

        self.preset_work_type = QLabel(self)
        self.preset_work_type.setWordWrap(True)
        self.preset_work_type.hide()
        self.override_goal = QPushButton('Override work type', self)
        self.override_goal.hide()
        # The work type follows the tabs: delivery when a destination is chosen,
        # otherwise the "What to run" choice on the Platforms tab. The row stays
        # as the shared model for presets and callers, hidden from view.
        self.work_type_row = QWidget(self)
        work_row = QHBoxLayout(self.work_type_row)
        work_row.setContentsMargins(0, 0, 0, 0)
        work_label = QLabel('&Work type')
        work_label.setBuddy(self.goal)
        work_label.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        work_row.addWidget(work_label)
        work_row.addWidget(self.goal, 1)
        work_row.addWidget(self.preset_work_type, 1)
        work_row.addWidget(self.override_goal)
        self.editor_layout.insertWidget(1, self.work_type_row)
        self.work_type_row.hide()
        self.preset_note = QLabel('Overrides for this run', self)
        self.preset_note.setAccessibleName('Preset override status')
        self.preset_note.hide()
        self.editor_layout.insertWidget(2, self.preset_note)

        # Keep programmatic callers on the same goal selection model.
        self.goal_group = QButtonGroup(self)
        self.goal_buttons = {}
        for value, text in (('validate', 'Run checks'), ('build', 'Build only'),
                            ('deliver', 'Prepare and deliver'), ('advanced', 'Project operation')):
            self.goal.addItem(text, value)
            button = QPushButton(self)
            button.setText(text)
            button.setCheckable(True)
            button.hide()
            self.goal_group.addButton(button)
            self.goal_buttons[value] = button
            button.clicked.connect(lambda checked=False, value=value: self.choose_goal(value))
        self.goal.activated.connect(lambda _: self.open_goal_section())
        self.blocker_strip = ActionStrip()
        self.blocker_strip.setAccessibleName('Resolve workflow requirements')
        self.blocker_strip.hide()
        self.blocker_actions, self.current_blockers = {}, ()
        self.body_layout.addWidget(self.blocker_strip)
        self.config_tabs = CurrentPageTabs()
        self.config_tabs.setAccessibleName('Workflow configuration')
        self.config_tabs.setUsesScrollButtons(True)
        style_tabs(self.config_tabs)
        # Source, Platforms, Delivery and Options are sections of one draft:
        # a segmented switch rather than another row of page tabs.
        self.config_tabs.setDocumentMode(True)
        self.config_tabs.tabBar().setProperty('segmented', True)
        self.config_tabs.tabBar().setDrawBase(False)
        self.config_pages, self.page_layouts, self.page_contents = {}, {}, {}
        # Each page scrolls on its own below the switch, so Source, Platforms,
        # Delivery and Options stay in reach however long a page is.
        for key, label in [('source', 'Source'), ('platforms', 'Platforms'), ('delivery', 'Delivery'), ('advanced', 'Options')]:
            content = QWidget(); body = QVBoxLayout(content); body.setContentsMargins(4, 4, 8, 4); body.setSpacing(6)
            body.addStretch()
            page = resizable_scroll_area(); page.setWidget(content)
            page.setAccessibleName(label + ' choices')
            self.config_tabs.addTab(page, label)
            self.config_pages[key], self.page_layouts[key], self.page_contents[key] = page, _StretchLast(body), content
        self.editor_layout.addWidget(self.config_tabs, 1)
        def section(key, label, expanded=True):
            item = ConfigurationSection(label, expanded=True)
            item.toggle.hide()
            self.sections[key] = item
            self.page_layouts['platforms' if key == 'validation' else key].addWidget(item)
            return item
        source = section('source', 'Source · which files to build')
        from .configuration_source_ui import SourceSelectionView
        self.source_selection = SourceSelectionView(source)
        source.body.addWidget(self.source_selection)
        self.source_mode = self.source_selection.source_mode
        self.revision = self.source_selection.revision
        self.source_form = self.source_selection.source_form
        self.source_summary = self.source_selection.source_summary
        platforms = section('platforms', 'Platforms · what to test and where')
        self.guided = QWidget()
        guided_layout = QVBoxLayout(self.guided)
        guided_layout.setContentsMargins(0, 0, 0, 0)
        self.platform_checks, self.platform_backends = {}, {}
        capability = getattr(project, 'journey_capability', None)
        self.selectable_backends = bool(capability and capability.get('selectable_backends'))
        self.platform_table = QTableWidget(0, 2)
        self.platform_table.setHorizontalHeaderLabels(['Platform', 'Run on'])
        self.platform_table.verticalHeader().hide()
        self.platform_table.setShowGrid(False)
        self.platform_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.platform_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.platform_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.platform_table.setAccessibleName('Platforms and testing locations')
        if capability:
            guided_layout.addWidget(self.platform_table)
            for target, row in capability['platforms'].items():
                control = QCheckBox(row.get('label', target).split(' (')[0])
                control.setAccessibleName('Validate ' + target)
                self.platform_checks[target] = control
                location = QComboBox()
                location.setAccessibleName('Run ' + target + ' tests on')
                location.addItems(tuple(project.backend_options(target, row['operation'])))
                if location.findText(row['backend']) < 0:
                    location.addItem(row['backend'])
                location.setCurrentText(row['backend'])
                location.setEnabled(False)
                self.platform_backends[target] = location
                index = self.platform_table.rowCount(); self.platform_table.insertRow(index)
                self.platform_table.setRowHeight(index, 38)
                self.platform_table.setCellWidget(index, 0, control)
                self.platform_table.setCellWidget(index, 1, location)
            self.size_platform_rows()
        else:
            note = QLabel('This project supports one platform per run. Choose Project operation to select a project workflow.')
            note.setWordWrap(True)
            guided_layout.addWidget(note)
        # What to run when nothing is delivered; choosing a destination means delivery.
        self.run_kind_row = QWidget()
        kind_row = QHBoxLayout(self.run_kind_row)
        kind_row.setContentsMargins(0, 0, 0, 4)
        kind_label = QLabel('What to run')
        kind_row.addWidget(kind_label)
        self.run_kind_group = QButtonGroup(self)
        self.run_kind_buttons = {}
        for value, text, tip in (('validate', 'Checks and tests', 'Run the selected platforms’ checks and tests'),
                                 ('build', 'Build only', 'Build without running tests'),
                                 ('advanced', 'Project operation', 'Run one of the project’s own operations')):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setToolTip(tip)
            button.setAccessibleName('What to run: ' + text)
            self.run_kind_group.addButton(button)
            self.run_kind_buttons[value] = button
            button.clicked.connect(lambda checked=False, value=value: self.choose_run_kind(value))
            kind_row.addWidget(button)
        kind_row.addStretch()
        self.run_kind_note = QLabel()
        self.run_kind_note.setWordWrap(True)
        self.run_kind_note.setStyleSheet('color: palette(placeholder-text); font-style: italic;')
        self.run_kind_buttons['advanced'].setVisible(bool(project.operations))
        platforms.body.addWidget(self.run_kind_row)
        platforms.body.addWidget(self.run_kind_note)
        self.last_run_kind = 'validate'
        platforms.body.addWidget(self.guided)
        self.legacy = QWidget()
        legacy_layout = QVBoxLayout(self.legacy)
        legacy_layout.setContentsMargins(0, 0, 0, 0)
        self.legacy_form = form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.operation, self.platform, self.backend, self.suite = (QComboBox() for _ in range(4))
        self.operation.addItems(project.operations)
        mark_unavailable_operations(self.operation, project)
        self.platform.addItems(project.platforms)
        self.suite.setAccessibleName('Test suite')
        for label, control in [('Platform', self.platform), ('Operation', self.operation), ('Run on', self.backend)]:
            control.setAccessibleName(label)
            form.addRow(label, control)
        form.addRow('Test suite', self.suite)
        self.run_controls = {}
        for name, entry in getattr(project, 'run_options', {}).items():
            control = QCheckBox(entry['label'])
            control.setChecked(entry.get('default', False))
            self.run_controls[name] = control
            form.addRow(control)
        legacy_layout.addLayout(form)
        platforms.body.addWidget(self.legacy)
        validation = section('validation', 'Validation · required checks', expanded=False)
        self.require_validation = QCheckBox('Require the destination’s platform checks\nto pass before delivery')
        self.require_validation.setChecked(True)
        self.require_validation.setEnabled(False)
        self.require_validation.hide()
        note = QLabel('Delivery waits for its platform’s required tests. Independent branches can continue if another platform fails.')
        note.setWordWrap(True)
        validation.body.addWidget(note)
        delivery = section('delivery', 'Delivery · destinations and recipients')
        self.delivery_options = DeliveryOptionsView(capability, delivery)
        delivery.body.addWidget(self.delivery_options)
        # Compatibility handles refer to controls owned by the delivery view.
        self.delivery_categories = self.delivery_options.delivery_categories
        self.destination_categories = self.delivery_options.destination_categories
        self.delivery_platform_pages = self.delivery_options.delivery_platform_pages
        self.destination_platforms = self.delivery_options.destination_platforms
        self.destination_checks = self.delivery_options.destination_checks
        self.destination_options = self.delivery_options.destination_options
        self.destination_forms = self.delivery_options.destination_forms
        self.destination_groups = self.delivery_options.destination_groups
        self.delivery_widgets = self.delivery_options.delivery_widgets
        from .run_fields_ui import RunFieldsView
        self.run_fields = RunFieldsView(project, self)
        self.run_fields.set_destination_forms(self.destination_forms)
        workflow_form = QFormLayout()
        self.sections['validation'].body.addLayout(workflow_form)
        self.run_fields.set_workflow_form(workflow_form)
        delivery.body.addWidget(self.run_fields)
        advanced = section('advanced', 'Advanced options · focused checks and build numbers', expanded=False)
        self.advanced_toggle = advanced.toggle
        self.options_form = advanced_form = QFormLayout()
        self.pattern = QLineEdit()
        self.pattern.setPlaceholderText('Blank runs the full declared suite')
        self.build_override = QSpinBox()
        self.build_override.setRange(0, 2147483647)
        self.build_override.setSpecialValueText('Automatic')
        self.release_tag = QLineEdit()
        self.release_tag.setPlaceholderText('Automatic · project naming policy')
        for label, control in [('Focused test pattern', self.pattern), ('Build number override', self.build_override),
                               ('Custom release identifier', self.release_tag)]:
            control.setAccessibleName(label)
            advanced_form.addRow(label, control)
        advanced.body.addLayout(advanced_form)
        # Per-run facts the project previews (next build numbers); read when the
        # section first opens, since it asks the project adapter.
        self.run_facts = QLabel(self)
        self.run_facts.setWordWrap(True)
        self.run_facts.setAccessibleName('Next build numbers')
        self.run_facts.setStyleSheet('color: palette(placeholder-text); font-style: italic;')
        self.run_facts.hide()
        advanced_form.insertRow(advanced_form.rowCount() - 1, '', self.run_facts)
        self._facts_queue = None
        advanced.toggle.toggled.connect(lambda expanded: expanded and self.read_run_facts())
        # Retain aggregate feedback for legacy callers; visible guidance belongs
        # to the owning setting and the actionable requirement buttons.
        self.readiness = QLabel(self)
        self.readiness.setWordWrap(True)
        self.readiness.setTextFormat(Qt.TextFormat.PlainText)
        self.readiness.setAccessibleName('Proposed choices and unresolved requirements')
        self.readiness.hide()
        for body in self.page_layouts.values():body.addStretch()
        self.source_selection.changed.connect(self.update_summary)
        self.goal.currentIndexChanged.connect(self.update_mode)
        for control in (*self.platform_checks.values(), *self.destination_checks.values()):
            control.toggled.connect(self.update_mode)
        # Only a person's click turns a run into a delivery; restoring a preset
        # sets the work type itself.
        for control in self.destination_checks.values():
            control.clicked.connect(self.destinations_changed)
        for location in self.platform_backends.values():
            location.currentTextChanged.connect(self.location_changed)
        for control in (self.operation, self.platform, self.backend, self.suite):
            control.currentIndexChanged.connect(self.update_mode)
        for control in self.run_fields.controls.values():
            control.textChanged.connect(self.refresh_proposal)
        self.run_fields.defaults_loaded.connect(self.refresh_proposal)
        self.update_mode()

    def size_platform_rows(self):
        table = self.platform_table
        height = table.horizontalHeader().sizeHint().height() + 2 * table.frameWidth()
        for index, control in enumerate(self.platform_checks.values()):
            row_height = max(control.sizeHint().height(), table.cellWidget(index, 1).sizeHint().height(),
                             self.fontMetrics().height()) + 12
            table.setRowHeight(index, row_height)
            height += row_height
        table.setFixedHeight(height)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in {QEvent.Type.FontChange, QEvent.Type.StyleChange} and hasattr(self, 'platform_table'):
            self.size_platform_rows()

    def choose_run_kind(self, value):
        """What to run without delivery; ignored while a destination is chosen."""
        self.last_run_kind = value
        if self.goal.currentData() != 'deliver':
            self.choose_goal(value)
        self.update_mode()

    def destinations_changed(self, *_):
        delivering = any(control.isChecked() for control in self.destination_checks.values())
        goal = self.goal.currentData()
        if delivering and goal != 'deliver':
            self.goal.setCurrentIndex(self.goal.findData('deliver'))
        elif not delivering and goal == 'deliver':
            self.goal.setCurrentIndex(self.goal.findData(self.last_run_kind))

    def choose_goal(self, value):
        self.goal.setCurrentIndex(self.goal.findData(value))
        self.open_goal_section()

    def open_goal_section(self):
        if self.goal.currentData() in {'advanced', 'build'}:
            self.open_section('platforms')

    def choose_source(self, *_):
        self.source_selection.choose_source()

    def source_revision_changed(self, *_):
        self.source_selection.source_revision_changed()

    @property
    def editor_scroll(self):
        """The scroll area of the page on screen (each choice page scrolls alone)."""
        return self.config_tabs.currentWidget()

    @property
    def editor(self):
        return self.editor_scroll.widget()

    def read_run_facts(self):
        """Ask the project for rows it marks "display": "run" and show them by the override."""
        if self._facts_queue is not None or not hasattr(self.project, 'load_settings'):
            return
        from queue import Queue
        from PySide6.QtCore import QRunnable, QThreadPool, QTimer
        queue = self._facts_queue = Queue()
        project = self.project

        class Read(QRunnable):
            def run(self):
                try:
                    queue.put(project.load_settings())
                except Exception as error:
                    queue.put(error)

        timer = QTimer(self)
        timer.setInterval(100)

        def poll():
            if queue.empty():
                return
            timer.stop()
            timer.deleteLater()  # One timer per read; don't let them accumulate.
            self._facts_queue = None
            self.show_run_facts(queue.get())
        timer.timeout.connect(poll)
        timer.start()
        QThreadPool.globalInstance().start(Read())

    def show_run_facts(self, rows):
        if not isinstance(rows, dict):
            return
        facts = [(entry.get('label') or name, entry.get('value'), entry.get('description', ''))
                 for name, entry in rows.items() if isinstance(entry, dict) and entry.get('display') == 'run']
        if not facts:
            return
        self.run_facts.setText('Next: ' + ' · '.join(f'{label} {value}' for label, value, _ in facts)
                               + '. Reserved when a build starts; set an override above to use another number.')
        self.run_facts.setToolTip('\n'.join(description for *_rest, description in facts if description))
        self.run_facts.show()

    def ensureWidgetVisible(self, widget):
        for key, content in self.page_contents.items():
            if content.isAncestorOf(widget):
                self.config_pages[key].ensureWidgetVisible(widget, 16, 32)
                return
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(widget)
                return
            parent = parent.parentWidget()

    def location_changed(self, *_):
        # Source selection stays explicit: changing hosts must not silently exclude edits.
        self.update_summary()

    def update_mode(self, *_):
        self.goal_buttons[self.goal.currentData()].setChecked(True)
        integrated = bool(self.platform_checks) and self.goal.currentData() in {'validate', 'deliver'}
        self.guided.setVisible(self.goal.currentData() in {'validate', 'deliver'})
        self.legacy.setVisible(not integrated)
        self.legacy_form.setRowVisible(self.operation, self.goal.currentData() == 'advanced')
        self.sections['validation'].setVisible(self.goal.currentData() in {'validate', 'deliver'} and bool(self.platform_checks))
        # Destinations live here, so the section stays available for every run.
        self.sections['delivery'].setVisible(True)
        goal = self.goal.currentData()
        if goal != 'deliver':
            self.last_run_kind = goal
        for value, button in self.run_kind_buttons.items():
            button.setChecked(value == ('validate' if goal == 'deliver' else goal))
            button.setEnabled(goal != 'deliver' or value == 'validate')
        self.run_kind_note.setText('Delivery runs the selected platforms’ checks first. Clear the destinations '
                                   'in Delivery to build only or run a project operation.' if goal == 'deliver' else '')
        self.run_kind_note.setVisible(goal == 'deliver')
        # Destinations are always available; choosing one makes this a delivery.
        self.config_tabs.setTabEnabled(self.config_tabs.indexOf(self.config_pages['delivery']), True)
        for target, location in self.platform_backends.items():
            location.setEnabled(self.platform_checks[target].isChecked() and self.selectable_backends)
        for name, options in self.destination_options.items():
            options.setVisible(self.goal.currentData() == 'deliver' and self.destination_checks[name].isChecked())
        for control in self.destination_checks.values():
            control.setEnabled(True)
        field_body = self.sections['advanced' if self.goal.currentData() in {'advanced', 'build'} else 'delivery'].body
        if self.goal.currentData() == 'deliver':
            categories = {self.destination_categories[name] for row in self.run_fields.fields
                if len(row.get('destinations', [])) > 1 for name in row['destinations']
                if name in self.destination_categories}
            if len(categories) == 1:
                field_body = self.delivery_categories[next(iter(categories))][1]
        # Section/category bodies contain controls only; the trailing stretch
        # belongs to the outer page. Shared choices follow the destinations.
        field_body.removeWidget(self.run_fields)
        field_body.addWidget(self.run_fields)
        self.run_fields.update_context(self.goal.currentData(),
            [name for name, control in self.destination_checks.items() if control.isChecked()], self.operation.currentText())
        self.legacy_form.setRowVisible(self.suite, self.goal.currentData() != 'build')
        self.options_form.setRowVisible(self.pattern, self.goal.currentData() != 'build')
        for control in self.run_controls.values():
            self.legacy_form.setRowVisible(control, self.goal.currentData() != 'build')
        self.update_summary()

    def update_summary(self, *_):
        revision = self.revision.text()
        if revision == 'working-tree':
            text = 'Current files capture your uncommitted edits for local builds and delivery.'
        elif revision == 'HEAD':
            text = 'Latest commit: uncommitted edits are excluded. This does not commit or push anything.'
        else:
            text = 'Specific revision: ' + (revision or 'Enter a commit, branch or tag') + '. Uncommitted edits are excluded.'
        if any(self.platform_checks[name].isChecked() and choice.currentText() == 'GitHub'
               for name, choice in self.platform_backends.items()):
            text += ' GitHub runs committed source; local edits are excluded.'
        self._source_help = text
        self.source_mode.setToolTip(text)
        self.source_mode.setAccessibleDescription(text)
        self.refresh_proposal()

    def refresh_proposal(self):
        from dataclasses import replace
        from .proposed_workflow import propose, ChoiceBlocker
        from .recipient_ui import RecipientPicker
        from .run_fields import parse_multiselect_ids
        recipients = {}
        for name, field in self.run_fields.controls.items():
            if isinstance(field, RecipientPicker):
                labels = {row['id']: row['label'].removesuffix(' · saved') for row in field.choices()}
                recipients[name] = [labels.get(key, key) for key in parse_multiselect_ids(field.text())]
        proposal = propose(capability=getattr(self.project, 'journey_capability', None), goal=self.goal.currentData(),
            revision=self.revision.text(), platforms=[name for name, item in self.platform_checks.items() if item.isChecked()],
            destinations=[name for name, item in self.destination_checks.items() if item.isChecked()],
            backends={name: item.currentText() for name, item in self.platform_backends.items()},
            operation=self.operation.currentText(), platform=self.platform.currentText(), backend=self.backend.currentText(), recipients=recipients, values=self.run_fields.values())
        blockers = list(proposal.blockers)
        for row in self.run_fields.fields:
            if row['id'] in self.run_fields.active_fields and row.get('kind') == 'multiselect' and not parse_multiselect_ids(self.run_fields.controls[row['id']].text()):
                if not any(blocker.field == row['id'] for blocker in blockers):
                    blockers.append(ChoiceBlocker('field.' + row['id'], row['label'] + '…',
                        'delivery' if self.goal.currentData() == 'deliver' else 'advanced',
                        next(iter(row.get('destinations', ())), ''), row['id']))
        proposal = replace(proposal, blockers=tuple(blockers))
        self.readiness.setText('\n'.join(proposal.messages))
        self.refresh_blockers(proposal.blockers)
        source_messages = [message for message in proposal.messages if 'committed source' in message]
        source_blocked = any(blocker.id == 'source' for blocker in proposal.blockers)
        self.source_summary.setText(('This work requires committed source. Choose Latest commit or a specific revision.'
            if source_messages else 'Enter a commit, branch or tag.') if source_blocked else self._source_help)
        self.source_summary.setVisible(True)
        source_help = '\n'.join((self._source_help, *source_messages))
        self.source_mode.setToolTip(source_help)
        self.source_mode.setAccessibleDescription(source_help)
        self.refresh_section_tabs(proposal)
        if proposal == self.current_proposal:
            return
        selected = self.proposed_flow.selected
        self.current_proposal = proposal
        self.proposed_flow.reset(proposal, preview=True)
        if selected in self.proposed_flow.canvas.cards:
            self.proposed_flow.selected = selected
            self.proposed_flow.set_facts({})

    def refresh_section_tabs(self, proposal):
        guided = bool(self.platform_checks) and self.goal.currentData() in {'validate', 'deliver'}
        platforms = [control.text() for control in self.platform_checks.values() if control.isChecked()] if guided else [self.platform.currentText()]
        destinations = [control.text() for control in self.destination_checks.values() if control.isChecked()] if self.goal.currentData() == 'deliver' else []
        revision = self.revision.text()
        source = {'working-tree': 'Current files', 'HEAD': 'Latest commit'}.get(revision, revision or 'Not selected')
        values = {'source': 'Source · ' + source,
                  'platforms': (f'Platforms ({len(platforms)})' if guided else 'Operation') + ' · ' + (', '.join(platforms) or 'None selected'),
                  'delivery': (f'Delivery ({len(destinations)})' if self.goal.currentData() == 'deliver' else 'Delivery') + ' · ' + (', '.join(destinations) or ('None selected' if self.goal.currentData() == 'deliver'
                      else 'Project workflow' if self.goal.currentData() == 'advanced' else 'Off')),
                  'advanced': 'Options'}
        issues = {node.section for node in proposal.phases if node.issue} | {row.section for row in proposal.blockers}
        warning = self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        for key in self.config_pages:
            index = self.config_tabs.indexOf(self.config_pages[key])
            label = {'source': 'Source', 'platforms': f'Platforms ({len(platforms)})' if guided else 'Operation',
                     'delivery': f'Delivery ({len(destinations)})', 'advanced': 'Options'}[key]
            self.config_tabs.setTabText(index, label)
            self.config_tabs.setTabIcon(index, warning if key in issues else QIcon())
            self.config_tabs.setTabToolTip(index, values[key])
        for category, (page, _) in self.delivery_categories.items():
            count = sum(control.isChecked() for name, control in self.destination_checks.items()
                if self.destination_categories[name] == category) if self.goal.currentData() == 'deliver' else 0
            if category == 'Mobile dev devices':
                from .run_fields import parse_multiselect_ids
                devices = {platform: set() for platform in ('android', 'ios', '')}
                destinations = getattr(self.project, 'journey_capability', {}).get('destinations', {})
                if self.goal.currentData() == 'deliver':
                    for name, control in self.destination_checks.items():
                        if not control.isChecked() or self.destination_categories[name] != category:
                            continue
                        field = self.run_fields.controls.get(destinations[name].get('recipient_field'))
                        if field is not None:
                            platform = self.destination_platforms.get(name, '')
                            devices.setdefault(platform, set()).update(parse_multiselect_ids(field.text()))
                count = sum(len(ids) for ids in devices.values())
                for platform in self.delivery_platform_pages[category]:
                    title = 'Android' if platform == 'android' else 'iOS'
                    self.delivery_options.platform_headings[category, platform].setText(f'{title} · {len(devices.get(platform, ())) } devices selected')
            unit = 'devices' if category == 'Mobile dev devices' else 'destinations'
            page.setTitle(f'{delivery_tab_label(category)} · {count} {unit} selected')

    def refresh_blockers(self, blockers):
        if blockers == self.current_blockers:
            return
        self.current_blockers = blockers
        self.blocker_actions = {}
        for blocker in blockers:
            button = SelectionSummary()
            button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning))
            button.set_summary(blocker.label)
            button.clicked.connect(lambda checked=False, blocker=blocker: self.open_blocker(blocker))
            self.blocker_actions[blocker.id] = button
        self.blocker_strip.set_buttons(list(self.blocker_actions.values()))

    def open_blocker(self, blocker):
        key = {'platforms': 'choose-platforms', 'delivery': 'choose-delivery'}.get(blocker.id, blocker.id)
        if blocker.id.startswith('recipients.'):
            key = 'deliver.' + blocker.target
        if key in self.proposed_flow.canvas.cards:
            self.proposed_flow.select(key)
        self.open_section(blocker.section, blocker.target)
        if blocker.field in self.run_fields.controls:
            self.run_fields.reveal(blocker.field)
            control = self.run_fields.controls[blocker.field]
            self.ensureWidgetVisible(control)
            control.setFocus(Qt.FocusReason.TabFocusReason)
        else:
            control = self.source_mode if blocker.section == 'source' else self.platform_checks.get(blocker.target)
            if control:
                control.setFocus(Qt.FocusReason.TabFocusReason)

    def show_source_blocker(self):
        from .proposed_workflow import ChoiceBlocker
        self.refresh_blockers((ChoiceBlocker('source', 'Choose source…', 'source'),
            *(blocker for blocker in self.current_blockers if blocker.id != 'source')))

    def open_proposed_card(self, key):
        if not key:
            return
        node = next(node for node in self.current_proposal.phases if node.id == key)
        self.open_section(node.section, node.target)

    def open_section(self, section, target=''):
        self.last_opened_section = section
        item = self.sections[section]
        item.reveal()
        self.config_tabs.setCurrentWidget(self.config_pages['platforms' if section == 'validation' else section])
        if section == 'source':
            control = self.source_mode
        elif section == 'delivery' and target in self.destination_checks:
            control = next((self.run_fields.controls[row['id']] for row in self.run_fields.fields
                if row.get('destinations') == [target] and row['id'] in self.run_fields.active_fields
                and not self.run_fields.controls[row['id']].isHidden()),
                self.destination_checks[target])
        elif section == 'platforms' and target in self.platform_checks:
            control = self.platform_checks[target]
        elif section == 'platforms':
            control = self.platform if self.goal.currentData() == 'advanced' or not self.platform_checks else next(iter(self.platform_checks.values()))
        elif section == 'delivery':
            control = next(iter(self.destination_checks.values()), self.delivery_options)
        elif section == 'advanced':
            control = self.pattern
        else:
            control = item.toggle
        self.ensureWidgetVisible(control)
        control.setFocus(Qt.FocusReason.OtherFocusReason)

    def selection(self):
        from .preparation import WorkflowSelection
        choices = self.choices()
        choices['run_overrides'] = self.run_fields.values()
        return WorkflowSelection.from_choices(choices)

    def preset_snapshot(self):
        """Capture displayed inputs, including inherited defaults, for a preset."""
        from PySide6.QtWidgets import QPlainTextEdit
        choices = self.choices()
        choices['run_overrides'] = {
            name: field.toPlainText() if isinstance(field, QPlainTextEdit) else field.text()
            for name, field in self.run_fields.controls.items()
        }
        return choices

    def preset_overrides(self, saved, choices):
        explicit = saved.get('run_overrides', {})
        inherited = {row['id']: row.get('default', '') for row in self.run_fields.fields if row.get('workflow_option')}
        return {
            key: value for key, value in choices['run_overrides'].items()
            if key in explicit or (key in self.run_fields.edited and (key not in inherited or value != inherited[key]))
        }

    def preset_matches(self, saved):
        choices = self.preset_snapshot()
        choices['run_overrides'] = self.preset_overrides(saved, choices)
        saved = dict(saved, run_overrides={key: value for key, value in saved.get('run_overrides', {}).items()
                                          if key in self.run_fields.controls})
        if saved.get('goal', 'deliver') != 'deliver' and 'selected_destinations' in saved:
            saved['selected_destinations'] = []
        for name in ('platform_backends', 'run_options'):
            choices[name] = {key: choices[name].get(key) for key in saved.get(name, {})}
        return all(choices.get(key) == value for key, value in saved.items())

    def update_preset(self, saved, baseline, choices):
        """Save edited fields while retaining the inheritance of a sparse preset."""
        updated = dict(saved)
        for name, value in choices.items():
            if name in {'platform_backends', 'run_options'}:
                edited = {key: item for key, item in value.items() if key in saved.get(name, {})
                          or item != baseline[name].get(key)}
                if edited or name in saved:
                    updated[name] = {**saved.get(name, {}), **edited}
            elif name == 'run_overrides':
                overrides = self.preset_overrides(saved, choices)
                if overrides or name in saved:
                    updated[name] = {**saved.get(name, {}), **overrides}
            elif name in saved or value != baseline.get(name):
                updated[name] = value
        return updated

    def defaults_loading(self):
        return self.run_fields.timer.isActive()

    def choices(self):
        return dict(build_override=self.build_override.value(),
            run_options={name: control.isChecked() for name, control in self.run_controls.items()},
            run_overrides=self.run_fields.saved_values(), suite='' if self.goal.currentData() == 'build' else self.suite.currentData() or '', goal=self.goal.currentData(),
            platform_backends={name: control.currentText() for name, control in self.platform_backends.items()},
            selected_platforms=[name for name, control in self.platform_checks.items() if control.isChecked()],
            # Only a delivery has destinations.
            selected_destinations=[name for name, control in self.destination_checks.items()
                                   if control.isChecked()] if self.goal.currentData() == 'deliver' else [], **{
            name: 'Build' if name == 'operation' and self.goal.currentData() == 'build' else getattr(self, name).currentText() if name in ('operation', 'platform', 'backend')
            else getattr(self, name).text()
            for name in ('operation', 'platform', 'backend', 'revision', 'pattern', 'release_tag')})

    def restore_choices(self, choices):
        from .registry import Registry
        Registry.validate_selections(choices)
        from .run_fields import validate_overrides
        validate_overrides(self.run_fields.fields, {name: value for name, value in choices.get('run_overrides', {}).items()
                                                  if name in self.run_fields.controls})
        # Restore dependent controls in a stable order, independent of JSON key order.
        for name in ('platform', 'operation', 'backend', 'suite', 'goal', 'revision', 'pattern', 'release_tag'):
            if name not in choices:
                continue
            control, value = getattr(self, name), choices[name]
            if name in ('suite', 'goal'):
                control.setCurrentIndex(max(0, control.findData(value)))
            elif name in ('platform', 'operation', 'backend'):
                if control.findText(value) < 0:
                    control.addItem(value)
                control.setCurrentText(value)
            else:
                control.setText(value)
        for name, controls in (('selected_platforms', self.platform_checks), ('selected_destinations', self.destination_checks)):
            if name in choices:
                for identifier, control in controls.items():
                    control.setChecked(identifier in choices[name])
        if self.goal.currentData() != 'deliver':
            # Older presets remembered destinations for runs that did not deliver.
            for control in self.destination_checks.values():
                control.setChecked(False)
        for target, value in choices.get('platform_backends', {}).items():
            if target in self.platform_backends:
                control = self.platform_backends[target]
                if control.findText(value) < 0:
                    control.addItem(value)
                control.setCurrentText(value)
        self.build_override.setValue(choices.get('build_override', 0))
        for name, control in self.run_controls.items():
            control.setChecked(choices.get('run_options', {}).get(name, self.project.run_options[name].get('default', False)))
        # A preset is a complete set of run inputs. Clear edits omitted by it.
        for name, field in self.run_fields.controls.items():
            if name in self.run_fields.edited and name not in choices.get('run_overrides', {}):
                from PySide6.QtWidgets import QPlainTextEdit
                row = self.run_fields.rows[name]
                value = str(self.run_fields.defaults.get(name, '[]' if row.get('kind') == 'multiselect' else row.get('default', '')))
                field.setPlainText(value) if isinstance(field, QPlainTextEdit) else field.setText(value)
                self.run_fields.edited.discard(name)
        self.run_fields.restore(choices.get('run_overrides', {}))
        self.update_mode()
