# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Explicit local diagnostic preview, isolated clipboard boundary and saved Manager reports."""
from queue import Empty, Queue
from PySide6.QtCore import QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QDialog, QDialogButtonBox,
    QHeaderView, QLabel, QPlainTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout)


class _PreviewJob(QRunnable):
    def __init__(self, factory, results):
        super().__init__()
        self.factory, self.results = factory, results

    def run(self):
        try:
            self.results.put((self.factory(True), self.factory(False)))
        except Exception:
            # File/format errors must not echo an unsanitized exception.
            self.results.put(('Diagnostic preview unavailable. Existing evidence is unchanged.',) * 2)


class DiagnosticPreview(QDialog):
    """The two frozen variants are generated from a caller-owned immutable snapshot.

    Workers retain only the factory and queue, never a widget. Close invalidates
    delivery even when a slow read is still retiring.
    """
    def __init__(self, text_factory, parent=None, *, clipboard=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle('Copy diagnostics')
        self.resize(760, 560)
        self.results, self.variants = Queue(), None
        self.retired = False
        self.write_clipboard = (lambda text: QApplication.clipboard().setText(text)) if clipboard is None else clipboard
        layout = QVBoxLayout(self)
        note = QLabel('Review this redacted text before copying it for manual sharing. Only the preview is copied.')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.include_excerpt = QCheckBox('Include log or traceback excerpt')
        self.include_excerpt.setChecked(True)
        self.include_excerpt.toggled.connect(self.update_preview)
        layout.addWidget(self.include_excerpt)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName('Exact diagnostic clipboard preview')
        self.preview.setPlainText('Preparing bounded diagnostic preview…')
        layout.addWidget(self.preview, 1)
        self.feedback = QLabel('Nothing has been copied.')
        layout.addWidget(self.feedback)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        self.copy_button = buttons.addButton('Copy', QDialogButtonBox.ButtonRole.ActionRole)
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(self.copy)
        layout.addWidget(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.receive)
        self.timer.start()
        QThreadPool.globalInstance().start(_PreviewJob(text_factory, self.results))

    def receive(self):
        if self.retired:
            return
        try:
            self.variants = self.results.get_nowait()
        except Empty:
            return
        self.timer.stop()
        self.update_preview()
        self.copy_button.setEnabled(True)

    def update_preview(self, *_):
        if self.variants and not self.retired:
            self.preview.setPlainText(self.variants[0 if self.include_excerpt.isChecked() else 1])
            self.feedback.setText('Nothing has been copied from this preview.')

    def copy(self):
        if self.variants and not self.retired:
            try:
                self.write_clipboard(self.preview.toPlainText())
            except Exception:
                self.feedback.setText('Could not copy. You can select the preview text manually.')
            else:
                self.feedback.setText('Copied. Paste it where you choose to share it.')

    def closeEvent(self, event):
        self.retired = True
        self.timer.stop()
        super().closeEvent(event)


def _when(record):
    from datetime import datetime
    try:
        return datetime.fromisoformat(record['started_at']).astimezone().strftime('%Y-%m-%d %H:%M')
    except (KeyError, TypeError, ValueError):
        return str(record.get('started_at', ''))[:16]


def _what(record):
    if record.get('state') == 'error':
        return 'Manager error · ' + (record.get('message') or record.get('exception') or 'details in report')[:120]
    return 'Closed unexpectedly · no cause recorded (force quit, crash or restart)'


class ManagerDiagnosticsDialog(QDialog):
    """Saved reports from earlier Manager sessions, opened from Manager settings or the notice."""
    changed = Signal()

    def __init__(self, store, records, warning='', parent=None):
        super().__init__(parent)
        from copy import deepcopy
        self.setWindowTitle('Manager diagnostics')
        self.resize(720, 420)
        self.store = store
        self.records = sorted((deepcopy(row) for row in records), key=lambda row: row.get('started_at', ''), reverse=True)
        layout = QVBoxLayout(self)
        intro = QLabel('Reports from earlier Manager sessions that stopped with an error or closed unexpectedly. '
                       'They describe the Manager app only: each run keeps its own outcome in Progress & results '
                       'and Project history. Dismiss a report once you no longer need it.')
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.warning = QLabel(warning)
        self.warning.setWordWrap(True)
        self.warning.setVisible(bool(warning))
        layout.addWidget(self.warning)
        self.table = QTableWidget(0, 2)
        self.table.setAccessibleName('Previous manager diagnostic')
        self.table.setHorizontalHeaderLabels(['Started', 'What happened'])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.update_buttons)
        self.table.doubleClicked.connect(lambda *_: self.inspect())
        layout.addWidget(self.table, 1)
        self.empty = QLabel('No saved diagnostics.')
        layout.addWidget(self.empty)
        self.feedback = QLabel('')
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        self.inspect_button = buttons.addButton('Inspect…', QDialogButtonBox.ButtonRole.ActionRole)
        self.dismiss_button = buttons.addButton('Dismiss', QDialogButtonBox.ButtonRole.ActionRole)
        self.dismiss_all_button = buttons.addButton('Dismiss all', QDialogButtonBox.ButtonRole.ActionRole)
        self.inspect_button.clicked.connect(self.inspect)
        self.dismiss_button.clicked.connect(lambda: self.dismiss([self.current()]))
        self.dismiss_all_button.clicked.connect(lambda: self.dismiss(list(self.records)))
        layout.addWidget(buttons)
        self.reload()

    def reload(self):
        self.table.setRowCount(0)
        for record in self.records:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(_when(record)))
            self.table.setItem(row, 1, QTableWidgetItem(_what(record)))
        if self.records:
            self.table.selectRow(0)
        self.table.setVisible(bool(self.records))
        self.empty.setVisible(not self.records)
        self.update_buttons()

    def current(self):
        rows = self.table.selectionModel().selectedRows() if self.records else []
        return self.records[rows[0].row()] if rows else None

    def update_buttons(self):
        self.inspect_button.setEnabled(self.current() is not None)
        self.dismiss_button.setEnabled(self.current() is not None and self.store is not None)
        self.dismiss_all_button.setEnabled(bool(self.records) and self.store is not None)

    def inspect(self):
        from .diagnostics import format_diagnostics
        record = self.current()
        if record is None:
            return
        context = dict(origin='Manager error', project='Not recorded', run_id=record['id'],
            error=record['message'], exception=record['exception'], traceback=record['stack'],
            evidence_status='Manager diagnostics only. Each run keeps its own outcome in its results.')
        DiagnosticPreview(lambda include: format_diagnostics(None, context=context, include_excerpt=include), self).show()

    def dismiss(self, records):
        from .manager_diagnostics import DiagnosticUnavailable
        kept = 0
        for record in [row for row in records if row is not None]:
            try:
                self.store.dismiss(record['id'])
            except (DiagnosticUnavailable, OSError):
                kept += 1
            else:
                self.records.remove(record)
        self.feedback.setText('' if not kept else
            f'{kept} report(s) could not be dismissed. They may belong to a Manager window that is still open.')
        self.reload()
        self.changed.emit()


def offer_manager_diagnostics(window, store, records, warning=''):
    """Hand saved reports to the window: a notice for real errors, the full list in Manager settings."""
    if hasattr(window, 'set_manager_diagnostics'):
        window.set_manager_diagnostics(store, records, warning)
    elif records or warning:
        ManagerDiagnosticsDialog(store, records, warning, window).open()
