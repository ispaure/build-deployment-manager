# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The Transfers tab: apps being sent to devices now, from any window, the CLI or an agent."""
import json
from pathlib import Path
from queue import Empty, Queue
import os
import subprocess
import sys
import tempfile
from threading import Thread
import time

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget

from .home_ui import DOT_COLOURS, ago, dot
from .ui_components import style_button

STATES = {
    'queued': ('Waiting for its turn', 'queued'), 'preparing': ('Preparing', 'running'),
    'copying': ('Copying and installing', 'running'), 'waiting': ('Waiting for the device', 'awaiting_review'),
    'verifying': ('Checking the installed app', 'running'), 'installed': ('Installed', 'passed'),
    'failed': ('Failed', 'failed'), 'not_installed': ('Not installed', 'failed'),
    'cancelled': ('Cancelled', 'cancelled'), 'interrupted': ('Interrupted', 'failed'),
}
UNLOCK_WAIT = 600


def size_text(size):
    size = size if isinstance(size, (int, float)) else 0
    return '' if not size else f'{size / 1e9:.1f} GB' if size >= 1e9 else f'{size / 1e6:.0f} MB'


def elapsed_text(row, now=None):
    from datetime import datetime, timezone
    try:
        started = datetime.fromisoformat(row['started_at'])
        ended = datetime.fromisoformat(row['finished_at']) if row.get('finished_at') else now or datetime.now(timezone.utc)
    except (KeyError, TypeError, ValueError):
        return ''
    if not row.get('live') and not row.get('finished_at'):
        return ''  # nobody knows when an interrupted one stopped
    seconds = max(0, int((ended - started).total_seconds()))
    return f'{seconds // 60}:{seconds % 60:02d}'


class ReadTransfers(QRunnable):
    def __init__(self, registry, results, scan):
        super().__init__()
        self.registry, self.results, self.scan = registry, results, scan

    def run(self):
        from .activity import run_alive, run_transfers, transfers
        runs = None
        try:
            if self.scan:
                from .bridge import ProjectBridge
                from .history import recent_runs
                from .test_storage import run_listing
                running = []
                for key in self.registry.read()['projects']:
                    try:
                        primary, extras, required = run_listing(ProjectBridge(self.registry, key))
                        rows = recent_runs(primary, 30, extra_directories=extras, plan_required=required) if primary else []
                    except Exception:  # a moved checkout only hides its own runs
                        continue
                    running += [row for row in rows if row.get('status') == 'running' and run_alive(row['path'])]
                runs = run_transfers(running)
            self.results.put((runs, transfers(), ''))
        except Exception as error:
            self.results.put((runs, [], str(error)))


def install_arguments(directory, device, apps):
    chosen = [value for app in apps for value in ('--app', app)] if apps is not None else ['--all']
    return ['-m', 'build_manager.cli', '--registry', str(directory), 'install-latest', '--device', device, *chosen,
            '--confirm', '--device-wait', str(UNLOCK_WAIT)]


def send_arguments(directory, device, key, result, sha256):
    return ['-m', 'build_manager.cli', '--registry', str(directory), 'send-build', str(Path(result).parent), '--project', key,
            '--device', device, '--sha256', sha256, '--confirm', '--device-wait', str(UNLOCK_WAIT)]


class InstallSignals(QObject):
    finished = Signal(str, str)  # device, problem ('' when every app was handled)


class InstallJob:
    """Runs the CLI in a session of its own, so closing the window never cuts an install short.

    It waits on a daemon thread: an install may wait minutes for an unlock, and a pool thread
    would hold up quitting the Manager for as long.
    """

    def __init__(self, arguments, device, signals):
        self.arguments, self.device, self.signals = arguments, device, signals

    def start(self):
        Thread(target=self.run, daemon=True).start()

    def run(self):
        source = Path(__file__).resolve().parents[1]
        environment = dict(os.environ, PYTHONPATH=os.pathsep.join((str(source), str(source.parent / 'vendor'))))
        options = dict(start_new_session=True) if os.name != 'nt' else dict(
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS)
        problem = ''
        try:
            with tempfile.TemporaryFile() as output:
                code = subprocess.Popen([sys.executable, *self.arguments], stdin=subprocess.DEVNULL, stdout=output,
                                        stderr=subprocess.DEVNULL, env=environment, **options).wait()
                output.seek(0)
                lines = output.read().decode('utf-8', 'replace').strip().splitlines()
            answer = json.loads(lines[-1]) if lines else {}
            if answer.get('error'):
                problem = str(answer['error'].get('message', ''))
            elif code and not answer.get('results'):
                problem = 'The install could not be started.'
            else:
                skipped = [row['detail'] for row in answer.get('results', []) if row['status'] == 'skipped']
                problem = ' '.join(dict.fromkeys(skipped))
                if not answer.get('results'):
                    problem = 'Every app on this device is already at its latest build.'
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            problem = str(error)
        try:
            self.signals.finished.emit(self.device, problem)
        except RuntimeError:
            pass  # the window closed; the installs went on


class TransfersView(QWidget):
    counted = Signal(int)
    settled = Signal()  # a transfer ended: installed builds may have changed
    retry_requested = Signal(str, str)

    def __init__(self, registry, parent=None):
        super().__init__(parent)
        from .devices_ui import table
        self.registry, self.labels, self.stopping = registry, {}, set()
        self.rows, self.runs, self.reading, self.scanned = [], [], False, 0
        self.live, self.dots, self.results = None, {}, Queue()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        self.list = table(['App', 'Device', 'Status', 'Time', 'Size', 'Started'], 'Transfers to devices')
        self.list.setSortingEnabled(False)  # live ones first, then newest
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.popup)
        self.list.currentItemChanged.connect(lambda *_: self.show_detail())
        layout.addWidget(self.list, 1)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail.setAccessibleName('Transfer details')
        row = QHBoxLayout()
        row.addWidget(self.detail, 1)
        self.cancel_button = style_button(QPushButton('Cancel transfer'), 'quiet')
        self.cancel_button.clicked.connect(lambda: self.cancel(self.current()))
        self.cancel_button.hide()
        row.addWidget(self.cancel_button, alignment=Qt.AlignmentFlag.AlignTop)
        self.clear_button = style_button(QPushButton('Clear finished'), 'quiet')
        self.clear_button.setToolTip('Empties this list only; installed apps and saved runs stay')
        self.clear_button.clicked.connect(self.clear_finished)
        row.addWidget(self.clear_button, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row)
        self.collector = QTimer(self)
        self.collector.setInterval(100)
        self.collector.timeout.connect(self.collect)
        self.reader = QTimer(self)
        self.reader.setInterval(1000)
        self.reader.timeout.connect(self.refresh)
        self.show_rows()

    # The Devices page starts and stops this, so the tab's count is right while another tab shows.
    def start(self):
        self.reader.start()
        self.collector.start()
        self.refresh()

    def stop(self):
        self.reader.stop()
        self.collector.stop()

    def refresh(self):
        if self.reading:
            return
        self.reading = True
        scan = time.monotonic() - self.scanned >= 5 or not self.scanned
        if scan:
            self.scanned = time.monotonic()
        QThreadPool.globalInstance().start(ReadTransfers(self.registry, self.results, scan))

    def collect(self):
        try:
            runs, _, error = self.results.get_nowait()
        except Empty:
            return
        self.reading = False
        if error:
            self.detail.setText('Transfers could not be read: ' + error)
            return
        if runs is not None:
            self.runs = runs
        from .activity import transfers
        self.set_rows(transfers(runs=self.runs))

    def set_rows(self, rows):
        live = {row['id'] for row in rows if row.get('live')}
        ended = self.live is not None and bool(self.live - live)
        self.rows, self.live = rows, live
        self.show_rows()
        self.counted.emit(len(live))
        if ended:
            self.settled.emit()

    def show_rows(self):
        from PySide6.QtWidgets import QTreeWidgetItem
        selected = self.current()
        self.list.blockSignals(True)
        self.list.clear()
        for row in self.rows:
            text, state = STATES.get(row.get('state'), ('Unknown', None))
            if row.get('attempt', 1) > 1 and row.get('state') == 'copying':
                text += f" (attempt {row['attempt']})"
            if row.get('sent') and row.get('state') == 'copying' and row.get('live'):
                text += f" · {size_text(row['sent'])} sent"
            name = row.get('project') or row.get('app') or row.get('package') or 'App'
            device = self.labels.get(row.get('device')) or row.get('device_name') or row.get('device', '')
            item = QTreeWidgetItem([name, device, text, elapsed_text(row), size_text(row.get('size')),
                                    ago(row.get('started_at', ''))])
            item.setData(0, Qt.ItemDataRole.UserRole, row['id'])
            item.setToolTip(0, row.get('app') or row.get('package') or '')
            item.setToolTip(2, row.get('detail') or '')
            colour = DOT_COLOURS.get(state, DOT_COLOURS[None])
            if colour not in self.dots:
                self.dots[colour] = dot(colour)
            item.setIcon(2, self.dots[colour])
            self.list.addTopLevelItem(item)
            if selected and row['id'] == selected['id']:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.clear_button.setEnabled(any(not row.get('live') for row in self.rows))
        self.show_detail()

    def current(self):
        item = self.list.currentItem()
        key = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        return next((row for row in self.rows if row['id'] == key), None)

    def show_detail(self):
        row = self.current()
        self.cancel_button.setVisible(bool(row and row.get('live') and row.get('request')))
        self.cancel_button.setEnabled(bool(row) and row.get('request') not in self.stopping)
        if row is None:
            self.detail.setText('Select a transfer for its details.' if self.rows else
                                'No transfers yet. Installs started here, from a run or from the command line show here.')
            return
        version = row.get('version', '')
        if version and row.get('build') and row['build'] != version:
            version += f" ({row['build']})"
        self.detail.setText(' · '.join(part for part in (
            row.get('detail') or STATES.get(row.get('state'), ('',))[0], version, row.get('package')) if part))

    def cancel(self, row):
        from .activity import request_cancel
        try:
            request_cancel(row['request'])
            self.stopping.add(row['request'])
            self.show_detail()
            self.say('Stopping…')
        except (OSError, ValueError) as error:
            self.say(str(error))

    def say(self, text):
        self.detail.setText(text)

    def clear_finished(self):
        from .activity import clear_finished
        clear_finished()
        self.refresh()

    def build_menu(self, row):
        menu = QMenu(self)
        if row.get('live') and row.get('request'):
            menu.addAction('Cancel transfer', lambda: self.cancel(row))
        elif row.get('live'):
            menu.addAction('Part of a run: cancel it from the run').setEnabled(False)
        if row.get('app') and not row.get('live') and row.get('state') != 'installed':
            menu.addAction('Send the latest build again', lambda: self.retry_requested.emit(row['device'], row['app']))
        if row.get('detail'):
            menu.addAction('Copy details', lambda: QGuiApplication.clipboard().setText(row['detail']))
        if row.get('run') and Path(row['run']).is_dir():
            menu.addAction('Show run folder', lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(row['run'])))
        return menu

    def popup(self, point):
        item = self.list.itemAt(point)
        if item is None:
            return
        self.list.setCurrentItem(item)
        menu = self.build_menu(self.current())
        if not menu.isEmpty():
            menu.exec(self.list.viewport().mapToGlobal(point))
        menu.deleteLater()
