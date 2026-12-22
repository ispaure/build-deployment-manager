# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Bulk clean up: analyze every project's caches, build outputs and saved-run files, then clean them all."""
from queue import Empty, Queue
import re
from threading import Event

from PySide6.QtCore import QRunnable, QSize, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QFont, QPainter, QPalette
from PySide6.QtWidgets import (QCheckBox, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QProgressBar,
                               QPushButton, QSizePolicy, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget)

from .ui_components import HeadingLabel, style_button

BYTES = Qt.ItemDataRole.UserRole + 1


def size_text(value):
    from commonUtils.filesystem import format_size
    return format_size(value or 0)


def _planned_bytes(row):
    """A selected row's planned saving: bulky files for saved-run evidence, the whole folder otherwise."""
    return row['action'].get('bulky_bytes') if row.get('source') == 'evidence' else row.get('allocated_bytes')


def kept_summary(analysis):
    """The main reason space is kept, such as 'Written in the last day +2 more'."""
    if analysis.error or not analysis.kept:
        return ''
    more = len(analysis.kept) - 1
    return analysis.kept[0][0] + (f' +{more} more' if more else '')


def kept_details(analysis, limit=8):
    """Each kept reason with its size and what to do about it, then the largest kept locations."""
    from .bulk_cleanup import KEPT_ADVICE, kept_label
    if analysis.error or not analysis.kept:
        return ''
    lines = [f'{label}: {size_text(amount)}. {KEPT_ADVICE[label]}' for label, amount in analysis.kept]
    lines.append('')
    lines.extend(f'{size_text(amount)}  ·  {kept_label(reason)}  ·  {path}\n    {reason}'
                 for path, reason, amount in analysis.kept_rows[:limit])
    if len(analysis.kept_rows) > limit:
        lines.append(f'…and {len(analysis.kept_rows) - limit} more')
    return '\n'.join(lines)


def advice(analysis, builds=True, evidence=True):
    """The call for one project: what cleanup does now and what to do about what it keeps."""
    from .bulk_cleanup import KEPT_CALL
    if analysis.error:
        return 'Could not analyze'
    rows = analysis.rows(builds, evidence)
    if rows:
        text = f'Clean up {len(rows)} location' + ('s' if len(rows) != 1 else '')
    else:
        text = 'Nothing now'
    unknown = analysis.unknown(builds, evidence)
    if unknown:
        text += f' · {unknown} size' + ('s' if unknown != 1 else '') + ' unknown'
    if analysis.kept and analysis.kept[0][1] > analysis.saved(builds, evidence):
        text += ' · ' + KEPT_CALL[analysis.kept[0][0]]
    return text


class SizeItem(QTreeWidgetItem):
    """Sorts size columns by bytes, not by their text."""

    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else 0
        mine, theirs = self.data(column, BYTES), other.data(column, BYTES)
        if mine is not None or theirs is not None:
            return (mine or 0) < (theirs or 0)
        return self.text(column).casefold() < other.text(column).casefold()


# A step message that ends with a path: "Checking file metadata · /a/b" or "Scanning /a/b".
_PATH = re.compile(r'^(?P<caption>.*?)(?: · | )(?P<path>(?:/|~/|[A-Za-z]:[\\/]).*)$')


def split_path(message):
    """(caption, path) for a progress message, with path '' when it names none."""
    match = _PATH.match(message or '')
    return (match['caption'], match['path']) if match else (message or '', '')


class Job(QRunnable):
    """Run work on the thread pool; events reach the window through a queue it polls.

    Progress is only replaced, never queued, so a fast scan costs one repaint per poll.
    """

    def __init__(self, work):
        super().__init__()
        self.work, self.events = work, Queue()
        self.cancelled = Event()
        self.message = ''
        self.progress = (0, 0, '')       # projects done, projects in all, message
        self.step_progress = (0, 0, '')  # the current project's own progress
        self.scope = (0, 0.0)            # (project index, fraction of its storage scopes done)

    def report(self, done, total, message):
        self.message = message
        if done != self.progress[0]:
            self.scope = (done, 0.0)
        self.progress = (done, total, message)

    def step(self, done, total, message):
        # Only a counted step (storage scope i of n) moves the bar; file counts have no total.
        if total:
            self.scope = (self.progress[0], max(self.scope[1], min(done / total, .99)))
        self.step_progress = (done, total, message)

    def run(self):
        try:
            value = self.work(self)
        except Exception as error:  # shown in the window, never raised on the worker
            from commonUtils.runtime.operations import OperationCancelled
            self.events.put(('done', None, '' if isinstance(error, OperationCancelled) else str(error)))
        else:
            self.events.put(('done', value, ''))


class StatusLine(QWidget):
    """One line of status that never wraps: the caption, then a path trimmed from its start.

    Its height is fixed, so changing text never moves the table above it.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.caption = self.path = ''
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName('Status')

    def sizeHint(self):
        return QSize(240, self.fontMetrics().height() + 4)

    def minimumSizeHint(self):
        return QSize(0, self.fontMetrics().height() + 4)

    def text(self):
        return self.caption + (' · ' + self.path if self.path else '')

    def setText(self, caption, path=''):
        if (caption, path) == (self.caption, self.path):
            return
        self.caption, self.path = caption, path
        self.setAccessibleDescription(self.text())
        self.setToolTip(self.text())  # the line may cut a long summary or path
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        metrics = self.fontMetrics()
        width = self.width()
        separator = ' · ' if self.path else ''
        # The caption keeps at least 40% of the line for the path; the path loses its start first.
        room = int(width * .6) if self.path else width
        caption = metrics.elidedText(self.caption + separator, Qt.TextElideMode.ElideRight, room)
        used = metrics.horizontalAdvance(caption)
        path = metrics.elidedText(self.path, Qt.TextElideMode.ElideLeft, max(0, width - used))
        baseline = (self.height() - metrics.height()) // 2 + metrics.ascent()
        painter.drawText(0, baseline, caption)
        painter.drawText(used, baseline, path)


class ProgressRow(QWidget):
    """A progress bar and a one-line status in a fixed-height row along the bottom of a window."""

    def __init__(self, parent=None, *, text_format=''):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.bar = QProgressBar()
        self.bar.setFixedWidth(200)
        self.bar.setTextVisible(bool(text_format))
        if text_format:
            self.bar.setFormat(text_format)
        self.bar.setAccessibleName('Progress')
        self.status = StatusLine()
        row.addWidget(self.bar)
        row.addWidget(self.status, 1)
        self.setFixedHeight(max(self.bar.sizeHint().height(), self.status.sizeHint().height()) + 2)

    def set_busy(self):
        """No total is known, such as while checking file metadata: animate instead of standing still."""
        if self.bar.maximum() != 0:
            self.bar.setRange(0, 0)

    def set(self, value, maximum):
        maximum = max(1, int(maximum))
        if self.bar.maximum() != maximum:
            self.bar.setRange(0, maximum)
        value = max(0, min(int(value), maximum))
        if self.bar.value() != value:
            self.bar.setValue(value)


def step_text(done, total, message):
    """The current step's caption and path, with a running count where no total is known."""
    caption, path = split_path(message)
    if done and not total and (caption.startswith('Checking file metadata') or caption.startswith('Scanning')):
        caption += f' · {done:,} files checked'
    return caption, path


def _table(headers, name, stretch=0):
    table = QTreeWidget()
    table.setHeaderLabels(headers)
    table.setAccessibleName(name)
    table.setRootIsDecorated(False)
    table.setUniformRowHeights(True)
    table.setSortingEnabled(True)
    table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
    header = table.header()
    for column in range(len(headers)):
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch if column == stretch
                                    else QHeaderView.ResizeMode.ResizeToContents)
    header.setStretchLastSection(False)
    return table


def _set_size(item, column, value, text=None):
    item.setText(column, size_text(value) if text is None else text)
    item.setData(column, BYTES, value)
    item.setTextAlignment(column, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)


class Totals(QGridLayout):
    """Three labelled totals along the bottom of a window."""

    def __init__(self, labels):
        super().__init__()
        self.values = []
        for column, label in enumerate(labels):
            caption = QLabel(label)
            caption.setStyleSheet('color: palette(placeholder-text);')
            value = QLabel('—')
            font = QFont(value.font())
            font.setPointSizeF(max(1, font.pointSizeF()) * 1.25)
            font.setWeight(QFont.Weight.DemiBold)
            value.setFont(font)
            value.setAccessibleName(label)
            self.addWidget(caption, 0, column)
            self.addWidget(value, 1, column)
            self.values.append(value)

    def show(self, *amounts):
        for label, amount in zip(self.values, amounts):
            label.setText(size_text(amount))


class BulkCleanupDialog(QDialog):
    """Every project's size, what cleanup would free, and the space left afterward."""

    # The analyses to clean, whether build outputs and whether saved-run files are included.
    cleanup_requested = Signal(object, bool, bool)

    COLUMNS = ('Project', 'Project size', 'Caches', 'Build outputs', 'Run & test files', 'Can clean up',
               'Kept', 'Why kept', 'After cleanup', 'Status')
    CACHES, BUILDS, EVIDENCE, CLEANABLE, KEPT, WHY, AFTER, STATUS = 2, 3, 4, 5, 6, 7, 8, 9
    CACHE_TEXT = ('Rebuildable caches: the next build may take longer. Build packages, run history and '
                  'test reports are kept.')
    BUILD_TEXT = ('Build outputs: prepared builds, snapshots and working files. Preparing again takes time, '
                  'and a retry or delivery that needs these exact files may no longer work. '
                  'Run history, test reports, published releases and installed apps are kept.')
    EVIDENCE_TEXT = ('Run & test files: copied installers (.ipa, .apk, zipped apps), logs, screenshots and '
                     'recordings in saved runs, and idle loose test-result folders whole. Run outcomes, '
                     'reports and receipts stay in History; a retry or delivery of those runs may need '
                     'a new build.')
    KEPT_TEXT = ('Kept: space every protection still holds, such as recent work, the newest builds, '
                 'runs awaiting review and Git clones with local work. Hover a row to see why and what to do.')

    SIMULATOR_COLUMNS = ('Simulator', 'Runtime', 'Owner', 'Size', 'Left-over app copies', 'Apps', 'Call')
    SIM_SIZE, SIM_DEAD, SIM_APPS, SIM_CALL = 3, 4, 5, 6
    SIMULATOR_TEXT = ('Simulators are measured but never erased or deleted here. Xcode creates a default '
                      'simulator for every runtime and device; apps installed into those belong to no project. '
                      'Erase or delete a simulator in Xcode › Devices and Simulators.')

    def __init__(self, registry, parent=None, *, analyze=None, simulators=...):
        super().__init__(parent)
        from .bulk_cleanup import analyze_all, analyze_simulators
        self.registry, self.analyze = registry, analyze or analyze_all
        # None skips simulators, such as on a host without iOS simulators.
        self.simulators = analyze_simulators if simulators is ... else simulators
        self.simulator_rows = None
        self.job = None
        self.analyses = []
        self.items = {}
        self.cleanup_running = False
        self.close_requested_while_busy = False
        self.setWindowTitle('Bulk clean up')
        self.resize(1180, 760)
        layout = QVBoxLayout(self)
        layout.addWidget(HeadingLabel('Bulk clean up'))
        self.include_builds = QCheckBox('Include build outputs')
        self.include_builds.setChecked(True)
        self.include_builds.setToolTip('Off: clean up rebuildable caches only')
        self.include_builds.toggled.connect(self.refresh_plan)
        self.include_evidence = QCheckBox('Include run and test files')
        self.include_evidence.setChecked(True)
        self.include_evidence.setToolTip('Off: keep copied installers, logs and screenshots in saved runs')
        self.include_evidence.toggled.connect(self.refresh_plan)
        choices = QHBoxLayout()
        choices.addWidget(self.include_builds)
        choices.addWidget(self.include_evidence)
        choices.addStretch()
        layout.addLayout(choices)
        self.explanation = QLabel()
        self.explanation.setWordWrap(True)
        layout.addWidget(self.explanation)
        # The recommendation is the longest text, so it takes the spare width.
        self.table = _table(self.COLUMNS, 'Cleanable space by project', stretch=self.STATUS)
        self.simulator_section = QWidget()
        section = QVBoxLayout(self.simulator_section)
        section.setContentsMargins(0, 6, 0, 0)
        section.addWidget(HeadingLabel('Simulators'))
        self.simulator_summary = QLabel('Simulators are measured after the projects.')
        self.simulator_summary.setWordWrap(True)
        self.simulator_summary.setAccessibleName('Simulator space')
        self.simulator_summary.setToolTip(self.SIMULATOR_TEXT)
        section.addWidget(self.simulator_summary)
        self.simulator_table = _table(self.SIMULATOR_COLUMNS, 'Simulator space', stretch=self.SIM_CALL)
        self.simulator_table.sortByColumn(self.SIM_SIZE, Qt.SortOrder.DescendingOrder)
        section.addWidget(self.simulator_table, 1)
        self.simulator_section.setVisible(self.simulators is not None)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.table)
        splitter.addWidget(self.simulator_section)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        self.totals = Totals(('Current space', 'Saved space', 'After cleanup', 'Kept by protections'))
        layout.addLayout(self.totals)
        self.progress_row = ProgressRow()
        self.progress, self.status = self.progress_row, self.progress_row.status
        layout.addWidget(self.progress_row)
        actions = QHBoxLayout()
        self.analyze_button = style_button(QPushButton('Analyze again'))
        self.analyze_button.clicked.connect(self.reload)
        self.stop_button = style_button(QPushButton('Stop'))
        self.stop_button.clicked.connect(self.stop)
        self.close_button = style_button(QPushButton('Close'))
        self.close_button.clicked.connect(self.reject)
        self.clean_button = style_button(QPushButton('Clean up all projects'), 'primary')
        self.clean_button.clicked.connect(self.request_cleanup)
        for button in (self.analyze_button, self.stop_button):
            actions.addWidget(button)
        actions.addStretch()
        actions.addWidget(self.close_button)
        actions.addWidget(self.clean_button)
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.collect)
        self.refresh_plan()
        QTimer.singleShot(0, self.reload)

    @property
    def builds(self):
        return self.include_builds.isChecked()

    @property
    def steps(self):
        """The bar's units: one per project, and one for simulators when they are measured."""
        return max(1, len(self.items) + (self.simulators is not None))

    @property
    def evidence(self):
        return self.include_evidence.isChecked()

    def refresh_plan(self, *_):
        """Show what the current choice would clean, without analyzing again."""
        tail = ' Each project rechecks its files before removal and keeps anything in use or protected.'
        self.explanation.setText(self.CACHE_TEXT + ('\n' + self.BUILD_TEXT if self.builds else '')
                                 + ('\n' + self.EVIDENCE_TEXT if self.evidence else '') + '\n' + self.KEPT_TEXT + tail)
        for analysis in self.analyses:
            self.show_row(analysis)
        self.show_totals()
        if self.job is None and self.analyses and not self.cleanup_running:
            self.status.setText(self.summary())
        self.update_buttons()

    def reload(self):
        if self.job is not None:
            return
        self.table.clear()
        self.items.clear()
        self.analyses = []
        self.simulator_rows = None
        self.simulator_table.clear()
        self.simulator_summary.setText('Simulators are measured after the projects.')
        projects = self.registry.read()['projects']
        for key, row in projects.items():
            item = SizeItem([row.get('name') or key] + [''] * (len(self.COLUMNS) - 2) + ['Waiting…'])
            item.setToolTip(0, str(row.get('root', '')))
            self.table.addTopLevelItem(item)
            self.items[key] = item
        self.progress.set(0, self.steps * 100)
        self.totals.show(0, 0, 0, 0)
        if not projects:
            self.status.setText('No projects are registered. Add a project to clean up its storage.')
            self.update_buttons()
            return

        def work(job):
            def publish(analysis):
                job.events.put(('project', analysis, ''))
            result = self.analyze(self.registry, cancelled=job.cancelled.is_set, report=job.report, publish=publish,
                                  step=job.step)
            if self.simulators is not None:
                count = len(projects)
                job.report(count, count, 'Simulators · Measuring simulators…')

                def simulator_report(done, total, message):
                    job.report(count, count, 'Simulators · ' + message)
                    job.step(done, total, message)
                try:
                    rows = self.simulators(cancelled=job.cancelled.is_set, report=simulator_report)
                except (OSError, ValueError) as error:  # simulators never hide the project analysis
                    job.events.put(('simulators', None, str(error) or type(error).__name__))
                else:
                    job.events.put(('simulators', rows, ''))
            return result
        self.job = Job(work)
        self.status.setText('Analyzing projects…')
        self.update_buttons()
        self.timer.start()
        QThreadPool.globalInstance().start(self.job)

    def stop(self):
        if self.job is not None:
            self.job.cancelled.set()
            self.status.setText('Stopping after the current step…')

    def collect(self):
        job = self.job
        if job is None:
            return
        self.show_progress(job, len(self.items))
        while True:
            try:
                kind, value, error = job.events.get_nowait()
            except Empty:
                break
            if kind == 'project':
                self.show_analysis(value)
                continue
            if kind == 'simulators':
                self.show_simulators(value, error)
                continue
            self.job = None
            self.timer.stop()
            finished = not job.cancelled.is_set() and not error
            self.progress.set((self.steps if finished else len(self.analyses)) * 100, self.steps * 100)
            if job.cancelled.is_set():
                self.status.setText('Analysis stopped. Projects not yet analyzed are not included.')
            elif error:
                self.status.setText('Analysis failed: ' + error)
            else:
                self.status.setText(self.summary())
            for item in self.items.values():
                if item.text(self.STATUS) in {'Waiting…', 'Analyzing…'}:
                    item.setText(self.STATUS, 'Not analyzed')
            self.update_buttons()
            if self.close_requested_while_busy:
                super().reject()
            return
        # Mark only the project being analyzed now, in registry order.
        index = job.progress[0]
        for position, item in enumerate(self.items.values()):
            if position == index and item.text(self.STATUS) == 'Waiting…':
                item.setText(self.STATUS, 'Analyzing…')

    def show_progress(self, job, count):
        """Overall progress across projects; the line names the project, its step and path."""
        if job.cancelled.is_set():
            return
        index, _total, message = job.progress
        scope_index, fraction = job.scope
        _done, total, step_message = job.step_progress
        if step_message and not total:
            # No total is known, such as while checking file metadata or measuring the checkout.
            self.progress.set_busy()
        else:
            self.progress.set((index + (fraction if scope_index == index else 0)) * 100, self.steps * 100)
        if not message:
            return
        name = message.split(' · ', 1)[0]
        caption, path = step_text(*job.step_progress)
        if index >= count and name == 'Simulators':
            self.status.setText('Simulators' + (' · ' + caption if caption else ''), path)
            return
        self.status.setText(f'{name} ({min(index + 1, count)} of {count})' + (' · ' + caption if caption else ''), path)

    def show_simulators(self, rows, error=''):
        """List simulators worth a look, largest first, and summarize the space by owner."""
        from .bulk_cleanup import OWNER_LABELS, notable_simulators, simulator_call, simulator_totals
        self.simulator_rows = rows
        self.simulator_table.clear()
        if rows is None:
            self.simulator_summary.setText('Simulators could not be measured' + (f': {error}' if error else '.')
                                           if error else 'No iOS simulators on this Mac.')
            return
        amounts = simulator_totals(rows)
        total = sum(value['bytes'] for value in amounts.values())
        count = sum(value['count'] for value in amounts.values())
        names = {owner: label if owner == 'xcode-default' else label.lower() for owner, label in OWNER_LABELS.items()}
        parts = [f"{amounts[owner]['count']} {names[owner]} ({size_text(amounts[owner]['bytes'])})"
                 for owner in amounts if amounts[owner]['count']]
        calls = sum(1 for row in rows if simulator_call(row) and not row.booted)
        text = f'{count} simulator' + ('s' if count != 1 else '') + f' use {size_text(total)}: ' + ', '.join(parts) + '.'
        text += (f' {calls} need' + ('s' if calls == 1 else '') + ' attention; see Call.') if calls else ' None needs attention.'
        self.simulator_summary.setText(text)
        for row in notable_simulators(rows):
            owner = row.project if row.owner == 'recorded' else OWNER_LABELS[row.owner]
            item = SizeItem([row.name + (' · booted' if row.booted else ''), row.runtime, owner, '', '', '', ''])
            item.setToolTip(0, row.udid)
            _set_size(item, self.SIM_SIZE, row.size)
            _set_size(item, self.SIM_DEAD, row.dead_bytes, size_text(row.dead_bytes) if row.dead_bytes else '—')
            item.setText(self.SIM_APPS, ', '.join(name for name, _ in row.apps) or '—')
            item.setToolTip(self.SIM_APPS, '\n'.join(f'{name}  ·  {size_text(amount)}' for name, amount in row.apps))
            call = simulator_call(row)
            item.setText(self.SIM_CALL, call or '—')
            item.setToolTip(self.SIM_CALL, call)
            self.simulator_table.addTopLevelItem(item)

    def show_analysis(self, analysis):
        self.analyses.append(analysis)
        self.show_row(analysis)
        self.show_totals()
        self.update_buttons()

    def show_row(self, analysis):
        item = self.items.get(analysis.key)
        if item is None:
            item = self.items[analysis.key] = SizeItem([analysis.name])
            self.table.addTopLevelItem(item)
        if analysis.error:
            for column in range(1, self.STATUS):
                _set_size(item, column, None, '—')
            item.setText(self.STATUS, 'Could not analyze')
            item.setToolTip(self.STATUS, analysis.error)
            return
        builds, evidence = self.builds, self.evidence
        _set_size(item, 1, analysis.project_bytes)
        _set_size(item, self.CACHES, analysis.cache_bytes,
                  size_text(analysis.cache_bytes) if analysis.cache_rows or analysis.xcode_rows else '—')
        has_builds = len(analysis.output_rows) > len(analysis.cache_rows) or analysis.build_bytes
        _set_size(item, self.BUILDS, analysis.build_bytes if builds else 0,
                  (size_text(analysis.build_bytes) if builds else 'Not included') if has_builds else '—')
        _set_size(item, self.EVIDENCE, analysis.evidence_bytes if evidence else 0,
                  (size_text(analysis.evidence_bytes) if evidence else 'Not included')
                  if analysis.evidence_rows else '—')
        item.setToolTip(self.EVIDENCE, '\n'.join(
            f"{size_text(row['action'].get('bulky_bytes'))}  ·  {row['path']}" for row in analysis.evidence_rows[:12]))
        rows = analysis.rows(builds, evidence)
        saved = analysis.saved(builds, evidence)
        _set_size(item, self.CLEANABLE, saved, size_text(saved) if rows else 'Nothing')
        _set_size(item, self.KEPT, analysis.kept_bytes, size_text(analysis.kept_bytes) if analysis.kept else '—')
        why = kept_summary(analysis)
        item.setText(self.WHY, why)
        details = kept_details(analysis)
        for column in (self.KEPT, self.WHY):
            item.setToolTip(column, details)
        _set_size(item, self.AFTER, analysis.after(builds, evidence))
        item.setText(self.STATUS, advice(analysis, builds, evidence))
        item.setToolTip(self.STATUS, '\n'.join(f"{row.get('label') or row['path']}  ·  "
                                               f"{size_text(_planned_bytes(row))}\n    {row['path']}"
                                               for row in rows))

    def show_totals(self):
        from .bulk_cleanup import totals
        amounts = totals(self.analyses, self.builds, self.evidence)
        self.totals.show(amounts['current'], amounts['saved'], amounts['after'], amounts['kept'])

    def summary(self):
        from .bulk_cleanup import totals
        cleanable = self.cleanable()
        failed = sum(1 for item in self.analyses if item.error)
        if not cleanable:
            text = 'Nothing can be cleaned up in any project with the current choices.'
        else:
            text = (f'{size_text(totals(self.analyses, self.builds, self.evidence)["saved"])} can be cleaned up in '
                    f'{len(cleanable)} ' + ('project.' if len(cleanable) == 1 else 'projects.'))
        kept = [item for item in self.analyses if not item.error and item.kept]
        if kept:
            largest = max(kept, key=lambda item: item.kept[0][1])
            label, amount = largest.kept[0]
            text += f' Largest kept reason: {largest.name}, {size_text(amount)} {label.lower()}.'
        if failed:
            text += f' {failed} project' + (' ' if failed == 1 else 's ') + 'could not be analyzed; hover its status.'
        return text

    def cleanable(self):
        return [item for item in self.analyses if item.cleanable(self.builds, self.evidence)]

    def update_buttons(self):
        busy = self.job is not None
        cleanable = self.cleanable()
        self.analyze_button.setEnabled(not busy and not self.cleanup_running)
        self.stop_button.setVisible(busy)
        self.include_builds.setEnabled(not self.cleanup_running)
        self.include_evidence.setEnabled(not self.cleanup_running)
        self.clean_button.setEnabled(not busy and not self.cleanup_running and bool(cleanable))
        if cleanable and not busy:
            from .bulk_cleanup import totals
            count = len(cleanable)
            saved = totals(self.analyses, self.builds, self.evidence)['saved']
            self.clean_button.setText(f'Clean up {size_text(saved)} in {count} '
                                      + ('project' if count == 1 else 'projects'))
        else:
            self.clean_button.setText('Clean up all projects')

    def set_cleanup_running(self, running):
        self.cleanup_running = running
        if running:
            self.status.setText('Cleanup is running in its own window.')
        self.update_buttons()

    def request_cleanup(self):
        cleanable = self.cleanable()
        if cleanable and self.job is None and not self.cleanup_running:
            self.cleanup_requested.emit(list(self.analyses), self.builds, self.evidence)

    def reject(self):
        if self.job is not None:
            # Stop the worker first; the window closes once it has drained.
            self.close_requested_while_busy = True
            self.stop()
            return
        self.timer.stop()
        super().reject()

    def closeEvent(self, event):
        if self.job is not None:
            event.ignore()
            self.reject()
            return
        super().closeEvent(event)


class BulkCleanupProgressDialog(QDialog):
    """Clean every analyzed project in turn, showing the space regained so far."""

    cleanup_finished = Signal()
    COLUMNS = ('Project', 'Planned', 'Regained', 'Status')

    def __init__(self, registry, analyses, parent=None, *, builds=True, evidence=True, clean=None):
        super().__init__(parent)
        from .bulk_cleanup import clean_all, totals
        self.registry, self.clean, self.builds, self.evidence = registry, clean or clean_all, builds, evidence
        self.analyses = [item for item in analyses if item.cleanable(builds, evidence)]
        self.current = sum(item.project_bytes for item in analyses)
        self.planned = totals(analyses, builds, evidence)['saved']
        self.regained = 0
        self.results = {}
        self.job = None
        self.close_requested = False
        self.setWindowTitle('Bulk clean up · progress')
        self.resize(720, 440)
        layout = QVBoxLayout(self)
        layout.addWidget(HeadingLabel('Cleaning up all projects'))
        self.regained_label = QLabel()
        self.regained_label.setAccessibleName('Space regained so far')
        layout.addWidget(self.regained_label)
        self.table = _table(self.COLUMNS, 'Cleanup progress by project')
        self.items = {}
        for analysis in self.analyses:
            item = SizeItem([analysis.name, '', '', 'Waiting'])
            _set_size(item, 1, analysis.saved(builds, evidence))
            _set_size(item, 2, 0)
            self.table.addTopLevelItem(item)
            self.items[analysis.key] = item
        layout.addWidget(self.table, 1)
        self.totals = Totals(('Space before', 'Regained', 'After cleanup'))
        layout.addLayout(self.totals)
        self.progress_row = ProgressRow(text_format='%v of %m projects')
        self.progress, self.status = self.progress_row.bar, self.progress_row.status
        self.progress.setRange(0, max(1, len(self.analyses)))
        self.status.setText('Starting…')
        layout.addWidget(self.progress_row)
        actions = QHBoxLayout()
        actions.addStretch()
        self.stop_button = style_button(QPushButton('Stop'))
        self.stop_button.setToolTip('Finish the item being removed, then stop before the next one')
        self.stop_button.clicked.connect(self.stop)
        self.close_button = style_button(QPushButton('Close'), 'primary')
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.stop_button)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.collect)
        self.update_totals()
        self.start()

    @property
    def running(self):
        return self.job is not None

    def start(self):
        def work(job):
            def publish(key, result):
                job.events.put(('project', (key, result), ''))
            return self.clean(self.registry, self.analyses, builds=self.builds, evidence=self.evidence,
                              cancelled=job.cancelled.is_set,
                              report=job.report, publish=publish, step=job.step)
        self.job = Job(work)
        self.close_button.setEnabled(False)
        self.timer.start()
        QThreadPool.globalInstance().start(self.job)

    def stop(self):
        if self.job is not None:
            self.job.cancelled.set()
            self.stop_button.setEnabled(False)
            self.status.setText('Stopping after the item being removed…')

    def update_totals(self):
        self.regained_label.setText(f'Regained {size_text(self.regained)} of {size_text(self.planned)} estimated')
        self.totals.show(self.current, self.regained, max(0, self.current - self.regained))

    def show_result(self, key, result):
        from .bulk_cleanup import INSTRUMENTS, INSTRUMENTS_LABEL
        item = self.items.get(key)
        if item is None and key == INSTRUMENTS:
            item = SizeItem([INSTRUMENTS_LABEL, '—', '', ''])
            _set_size(item, 2, 0)
            self.table.addTopLevelItem(item)
            self.items[key] = item
        if item is None:
            return
        if result is None:
            item.setText(3, 'Cleaning…')
            self.table.scrollToItem(item)
            return
        self.results[key] = result
        _set_size(item, 2, result.get('regained', 0))
        removed = len(result.get('removed', ()))
        if result.get('failed'):
            status = 'Failed'
        elif result.get('cancelled') and not removed:
            status = 'Stopped'
        elif result.get('blocked'):
            status = 'Busy · try again later'
        elif removed:
            status = f'Done · {removed} removed'
        else:
            status = 'Nothing removed'
        if result.get('skipped') and status.startswith('Done'):
            status += f' · {len(result["skipped"])} kept'
        item.setText(3, status)
        details = [result.get('blocked', '')] + list(result.get('failed', ())) + list(result.get('skipped', ()))
        item.setToolTip(3, '\n'.join(line for line in details if line))
        self.regained = sum(value.get('regained', 0) for value in self.results.values())
        self.progress.setValue(sum(1 for done in self.results if done != INSTRUMENTS))
        self.update_totals()

    def collect(self):
        job = self.job
        if job is None:
            return
        if job.message and not job.cancelled.is_set():
            name = job.message.split(' · ', 1)[0]
            caption, path = step_text(*job.step_progress)
            self.status.setText(name + (' · ' + caption if caption else ''), path)
        while True:
            try:
                kind, value, error = job.events.get_nowait()
            except Empty:
                return
            if kind == 'project':
                self.show_result(*value)
                continue
            self.job = None
            self.timer.stop()
            self.stop_button.setEnabled(False)
            self.close_button.setEnabled(True)
            self.progress.setValue(self.progress.maximum() if not job.cancelled.is_set() else len(self.results))
            problems = sum(1 for result in self.results.values() if result.get('failed') or result.get('blocked'))
            if error:
                text = 'Cleanup failed: ' + error
            elif job.cancelled.is_set():
                text = 'Cleanup stopped.'
            else:
                text = 'Cleanup finished.'
            text += f' Regained {size_text(self.regained)}.'
            if problems:
                text += f' {problems} project' + (' ' if problems == 1 else 's ') + 'need attention; hover its status.'
            self.status.setText(text)
            self.cleanup_finished.emit()
            if self.close_requested:
                super().reject()
            return

    def reject(self):
        if self.job is not None:
            # Never abandon a removal midway: stop, then close once it has drained.
            self.close_requested = True
            self.stop()
            return
        self.timer.stop()
        super().reject()

    def closeEvent(self, event):
        if self.job is not None:
            event.ignore()
            self.reject()
            return
        super().closeEvent(event)
