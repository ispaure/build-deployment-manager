# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Launch buttons for the builds a run retained; the work runs in ``app_launch`` off the GUI thread."""
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QMenu, QPushButton

from .app_launch import LaunchError, action_label, launch, launchables


class _Signals(QObject):
    progress = Signal(str, str)
    finished = Signal(str, str)
    failed = Signal(str, str)


class LaunchJob(QRunnable):
    def __init__(self, item, signals):
        super().__init__()
        self.item, self.signals = item, signals

    def run(self):
        key = self.item.sha256
        try:
            message = launch(self.item, progress=lambda text: self.signals.progress.emit(key, text))
        except LaunchError as error:
            self.signals.failed.emit(key, str(error))
        except Exception as error:  # A launch failure must never end the GUI.
            self.signals.failed.emit(key, f'{type(error).__name__}: {error}')
        else:
            self.signals.finished.emit(key, message)


class LaunchController(QObject):
    """Owns the run's Launch button and menu, and the per-step launch actions.

    ``refresh`` takes the displayed run's step facts. ``status`` receives one-line
    progress and outcomes; ``error`` receives (title, message) for failures.
    """
    changed = Signal()

    def __init__(self, parent, *, status=None, error=None, platform=None):
        super().__init__(parent)
        self.status = status or (lambda text: None)
        self.error = error or (lambda title, text: None)
        self.platform = platform
        self.items = []
        self.by_record = {}
        self.running = {}
        self.signature = None
        self.signals = _Signals(self)
        self.signals.progress.connect(self._progress)
        self.signals.finished.connect(self._finished)
        self.signals.failed.connect(self._failed)
        self.button = QPushButton('Launch build')
        self.button.setAccessibleName('Launch a build from this run')
        self.button.hide()
        self.menu = QMenu(self.button)
        self.button.clicked.connect(self._clicked)

    # What can be launched -------------------------------------------------------------

    def refresh(self, phases, evidence_root=None):
        rows = [row for row in phases if isinstance(row, dict)]
        signature = (str(evidence_root), tuple((row.get('id'), row.get('status'), tuple(
            (a.get('path'), a.get('sha256')) for a in row.get('artifacts') or () if isinstance(a, dict)))
            for row in rows))
        if signature != self.signature:
            self.signature = signature
            self.items = launchables(rows, evidence_root, platform=self.platform)
            by_digest = {item.sha256: item for item in self.items}
            # Artifact rows name the path the report recorded; one file can be retained twice.
            self.by_record = {artifact['path']: by_digest[artifact.get('sha256')] for row in rows
                              for artifact in row.get('artifacts') or ()
                              if isinstance(artifact, dict) and artifact.get('path') and artifact.get('sha256') in by_digest}
            self._present()
        return self.card_actions()

    def available(self):
        return [item for item in self.items if item.available]

    def for_step(self, step):
        return [item for item in self.items if item.step == step]

    def for_record(self, path):
        """The build behind an artifact path as the run report records it."""
        return self.by_record.get(path)

    def card_actions(self):
        """{step: (label, tooltip)} for steps with one or more builds that open here."""
        actions = {}
        for item in self.available():
            if item.step in actions:
                actions[item.step] = ('Launch…', 'Choose which build of this step to open.')
            else:
                actions[item.step] = (action_label(item.target), item.label() + '. Opens the retained build; '
                                      'the run and its evidence stay unchanged.')
        return actions

    def _present(self):
        self.menu.clear()
        available = self.available()
        busy = bool(self.running)
        if len(available) == 1 and len(self.items) == 1:
            item = available[0]
            self.button.setText(item.label())
            self.button.setToolTip(item.name + ' from ' + item.step + '. Opens the retained build; '
                                   'the run and its evidence stay unchanged.')
            self.button.setMenu(None)
        else:
            self.button.setText('Launch build…')
            self.button.setToolTip('Open one of the builds this run retained.')
            self.add_menu_actions(self.menu, self.items)
            self.button.setMenu(self.menu if self.items else None)
        self.button.setVisible(bool(available))
        self.button.setEnabled(bool(available) and not (busy and len(available) == 1))
        self.changed.emit()

    # Launching ------------------------------------------------------------------

    def _clicked(self):
        available = self.available()
        if len(available) == 1 and len(self.items) == 1:
            self.start(available[0])

    def add_menu_actions(self, menu, items):
        """One action per build in menu (a context menu or the button's), disabled with the reason
        when it cannot open here or is already opening. Returns the actions added."""
        actions = []
        for item in items:
            action = menu.addAction(item.label() + ('' if item.available else ' — not on this computer'))
            action.setToolTip(item.issue or item.name + ' from ' + item.step)
            action.setEnabled(item.available and item.sha256 not in self.running)
            action.triggered.connect(lambda checked=False, item=item: self.start(item))
            actions.append(action)
        if actions:
            menu.setToolTipsVisible(True)
        return actions

    def builds_of(self, steps):
        return [item for item in self.items if item.step in steps]

    def request_steps(self, steps):
        """A card's action: open its one build, or choose among its several."""
        items = [item for item in self.builds_of(steps) if item.available]
        if len(items) == 1:
            self.start(items[0])
        elif items:
            menu = QMenu(self.button)
            self.add_menu_actions(menu, items)
            self.popup(menu)

    def popup(self, menu):
        menu.exec(QCursor.pos())

    def start(self, item):
        if item.issue:
            self.error('Cannot open this build here', item.issue)
            return False
        if item.sha256 in self.running:
            self.status(item.title + ' is already opening.')
            return False
        self.running[item.sha256] = item
        self.status('Preparing ' + item.title + '…')
        self._present()
        QThreadPool.globalInstance().start(LaunchJob(item, self.signals))
        return True

    def _progress(self, key, text):
        if key in self.running:
            self.status(text)

    def _finished(self, key, message):
        self.running.pop(key, None)
        self.status(message)
        self._present()

    def _failed(self, key, message):
        item = self.running.pop(key, None)
        title = 'Could not open ' + (item.title if item else 'the build')
        self.status(title + ': ' + message)
        self.error(title, message)
        self._present()
