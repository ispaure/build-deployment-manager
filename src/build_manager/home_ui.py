"""Home: every registered project, what is running and each project's saved runs."""
from datetime import datetime, timezone
from time import monotonic
from queue import Empty, Queue
from threading import Event

from PySide6.QtCore import QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QPushButton, QSplitter, QToolButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from .delivery_steps import shown, succeeded
from .history_ui import RunHistoryView
from .run_activity import compact, describe, waiting_for_device, waiting_only
from .source_freshness import FRESHNESS_ORDER, freshness_text, freshness_tooltip
from .ui_components import HeadingLabel, style_button

# passed_partial: the build and its checks passed, a delivery did not (delivery_steps.display).
OUTCOMES = {'passed': 'Completed', 'passed_partial': 'Completed*', 'awaiting_review': 'Needs approval',
            'unknown': 'Unknown outcome', 'failed': 'Failed', 'cancelled': 'Cancelled', 'running': 'Running', 'queued': 'Queued',
            'unreadable': 'Unreadable record'}


def ago(started, now=None):
    """A short relative time such as "3 h ago"; blank when the record has no readable time."""
    try:
        moment = datetime.fromisoformat(started)
    except (TypeError, ValueError):
        return ''
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    seconds = max(0, ((now or datetime.now(timezone.utc)) - moment).total_seconds())
    for size, unit in ((86400 * 7, 'wk'), (86400, 'd'), (3600, 'h'), (60, 'min')):
        if seconds >= size:
            return f'{int(seconds // size)} {unit} ago'
    return 'just now'


# Status colours: running blue, success green, needs attention amber, failure red, none grey.
DOT_COLOURS = {'running': '#2f7fd8', 'passed': '#2e9d55', 'passed_partial': '#2e9d55', 'awaiting_review': '#d49a1a',
               'cancelled': '#d49a1a', 'failed': '#d0453b', 'unknown': '#d0453b', 'unreadable': '#d0453b', None: '#9a9a9a'}
# Chip tones from ui_components.status_colors, which has a light and a dark set.
CHIP_TONES = {'passed': 'passed', 'passed_partial': 'passed', 'running': 'running', 'queued': 'running',
              'awaiting_review': 'awaiting_review', 'cancelled': 'awaiting_review', 'failed': 'failed', 'unknown': 'failed', 'unreadable': 'failed'}


def dot(colour, size=12):
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(colour))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(2, 2, size - 4, size - 4)
    painter.end()
    return QIcon(pixmap)


def success_rate(rows, days=30, now=None):
    """(runs, completed) over the last `days` days, counting only records with a readable time.

    A run that passed short of its deliveries (Completed*) counts as completed."""
    now = now or datetime.now(timezone.utc)
    recent = []
    for row in rows or ():
        try:
            moment = datetime.fromisoformat(row.get('started_at', ''))
        except (TypeError, ValueError):
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        if (now - moment).days < days:
            recent.append(row)
    return len(recent), sum(succeeded(row) for row in recent)


def moment_of(row):
    """A saved run's start as an aware datetime, or None when it has no readable time."""
    try:
        moment = datetime.fromisoformat((row or {}).get('started_at', ''))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def newest_first(rows):
    """Saved runs by start time, newest first.

    History reads the most recently written records; storage retention rewrites an older
    run's record when it compacts it, so write order is not run order. Unreadable times sort last.
    """
    return sorted(rows, key=lambda row: (moment_of(row) or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)


def last_success(rows):
    """The newest saved run that completed, or None; Completed* counts."""
    return next((row for row in rows or () if succeeded(row)), None)


def last_success_text(rows, now=None):
    if rows is None:
        return '…'
    row = last_success(rows)
    return (ago(row.get('started_at', ''), now) or 'Yes') if row else 'Never'


def headline(rows):
    """The run the project list describes: one going on now, wherever it was started, else the newest."""
    return next((row for row in rows or () if row.get('live')), rows[0] if rows else None)


def live_count(rows):
    return sum(bool(row.get('live')) for row in rows or ())


def with_live_runs(rows, records, project):
    """Mark the runs some process controls now, and add those that saved runs do not show.

    ``records`` are activity.live_runs(): a run being prepared has no saved run yet, and one
    writing to a folder of its own is outside the project's results. A run recorded as
    running whose process is gone stays in History but is not called live.
    """
    from pathlib import Path
    from .activity import run_alive
    from .history import saved_row
    rows = [dict(row, live=run_alive(row['path'])) if row.get('status') in ('running', 'queued') and row.get('path')
            else row for row in rows]
    listed = {str(Path(row['path']).parent.resolve()) for row in rows if row.get('path')}
    for record in records:
        root = record.get('checkout')
        if root != project.get('root') if root else record.get('project') != project.get('name'):
            continue
        if record.get('state') == 'preparing':
            rows.append(dict(path='', status='queued', live=True, preparing=True, operation=record.get('operation', ''),
                             started_at=record['started_at'], project=record.get('project', '')))
        elif record.get('output') and record['output'] not in listed:
            row = saved_row(Path(record['output']) / 'result.json')
            if row is not None:
                rows.append(dict(row, live=True))
    return newest_first(rows)


def last_run_state(rows, busy=False, unavailable=False):
    """The Last run column's state: running, the newest run's outcome, or None."""
    if busy:
        return 'running'
    if unavailable:
        return 'unreadable'
    return shown(headline(rows)) if rows else None


def last_run_text(state, rows):
    if state == 'running':
        return 'Running'
    if state == 'unreadable' and not rows:
        return 'Unavailable'
    if rows is None:
        return 'Reading…'
    if state is None:
        return 'No runs'
    return OUTCOMES.get(state, state)


# Project list columns; the list sorts by Last success, newest first, until another header is clicked.
NAME_COLUMN, SUCCESS_COLUMN, CHANGES_COLUMN, RESULT_COLUMN = range(4)
SORT_ROLE = Qt.ItemDataRole.UserRole + 1
RESULT_ORDER = {'running': 0, 'queued': 0, 'failed': 1, 'unknown': 1, 'unreadable': 1, 'awaiting_review': 2,
                'cancelled': 3, 'passed_partial': 4, 'passed': 5, None: 6}


class ProjectItem(QTreeWidgetItem):
    """One project row; time and outcome columns sort by value, not by their text."""

    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else NAME_COLUMN
        mine, theirs = self.data(column, SORT_ROLE), other.data(column, SORT_ROLE)
        if mine is None or theirs is None or mine == theirs:
            return self.text(NAME_COLUMN).casefold() < other.text(NAME_COLUMN).casefold()
        return mine < theirs


class ProjectList(QTreeWidget):
    """The Home project list: Project, Last success, Latest changes and Last run columns."""

    def __init__(self):
        super().__init__()
        self.setColumnCount(4)
        self.setHeaderLabels(['Project', 'Last success', 'Latest changes', 'Last run'])
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        header = self.header()
        # Names and times fit their text; Last run takes the rest and elides what a working
        # run says about itself, which its tooltip gives whole.
        header.setStretchLastSection(True)
        for column in (NAME_COLUMN, SUCCESS_COLUMN, CHANGES_COLUMN):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(RESULT_COLUMN, QHeaderView.ResizeMode.Stretch)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        header.setSortIndicatorShown(True)
        self.setSortingEnabled(True)
        self.sortByColumn(SUCCESS_COLUMN, Qt.SortOrder.DescendingOrder)
        self.headerItem().setToolTip(SUCCESS_COLUMN, 'How long ago the newest completed run started')
        self.headerItem().setToolTip(CHANGES_COLUMN, 'Whether the newest completed run was built from the latest '
                                                    'commit of the project\'s source')
        self.headerItem().setToolTip(RESULT_COLUMN, 'Whether the newest run completed, or what it is doing now')

    def count(self):
        return self.topLevelItemCount()

    def item(self, index):
        return self.topLevelItem(index)

    def addItem(self, item):
        self.addTopLevelItem(item)


class ReadProjects(QRunnable):
    """Reads saved runs for each project from disk only; no project adapter is invoked."""

    def __init__(self, registry, keys, results):
        super().__init__()
        self.registry, self.keys, self.results = registry, keys, results
        self.cancelled = Event()

    def run(self):
        from .bridge import ProjectBridge
        from .history import recent_runs
        from .test_storage import run_listing
        try:
            from .scheduler import queue_snapshot
            self.results.put((None, queue_snapshot(), '', [], None))  # the host line, for what runs wait on
        except Exception:  # a queue that can't be read only loses the waiting detail
            self.results.put((None, {}, '', [], None))
        from .activity import live_runs
        try:
            records, projects = live_runs(), self.registry.read()['projects']
        except (OSError, ValueError):
            records, projects = [], {}
        for key in self.keys:
            if self.cancelled.is_set():
                return
            try:
                primary, extras, plan_required = run_listing(ProjectBridge(self.registry, key))
                rows = newest_first(recent_runs(primary, 100, self.cancelled.is_set, extra_directories=extras,
                                                plan_required=plan_required)) if primary else []
                rows = with_live_runs(rows, records, projects.get(key, {}))
            except Exception as error:  # a moved or broken checkout is shown, never raised
                self.results.put((key, [], str(error), [], None))
                continue
            try:
                # Reports are read once per change; the newest build of each kind opens from Home,
                # after the checkout's own launch script for this system, if it has one.
                from .app_launch import checkout_launchers, latest_builds
                project = self.registry.read()['projects'].get(key, {})
                builds = [(item, dict(path=item.path)) for item in
                          checkout_launchers(project.get('root', ''), project.get('name') or key)]
                builds += latest_builds(rows)
            except Exception:  # a build list never hides the run history
                builds = []
            try:
                # Only Git is asked: the commit the newest completed run recorded against HEAD.
                from .source_freshness import declared_source, freshness
                root = project.get('root', '')
                changes = freshness(root, rows, declared_source(root)) if root else None
            except Exception:  # a checkout Git can't read only leaves the column blank
                changes = None
            self.results.put((key, rows, '', builds, changes))


class ReadActive(QRunnable):
    """The simulators and emulators running now; reading never changes one."""

    def __init__(self, registry, results):
        super().__init__()
        self.registry, self.results = registry, results

    def run(self):
        from .running_devices import active
        try:
            self.results.put(active(self.registry))
        except Exception:  # an unreadable list hides the section, never the page
            self.results.put([])


class ReadNotes(QRunnable):
    """Expiry warnings for every project, from saved runs and installed signing profiles."""

    def __init__(self, registry, histories, results):
        super().__init__()
        self.registry, self.histories, self.results = registry, histories, results

    def run(self):
        from .expiry import project_notes
        try:
            self.results.put(project_notes(self.registry, self.histories))
        except Exception:  # a warning that can't be worked out never hides the page
            self.results.put({})


def live_signature():
    """Changes when a run starts or ends anywhere on this Mac; cheap enough to ask every two seconds."""
    from .activity import live_runs
    try:
        return frozenset((row['id'], row.get('state')) for row in live_runs())
    except (OSError, ValueError):
        return frozenset()


class HomeView(QWidget):
    """The window opens here: pick a project, start a run or open a saved one."""
    new_run_requested = Signal(str)
    preset_run_requested = Signal(str, str)
    saved_run_requested = Signal(str, str)
    open_run_requested = Signal(object)
    settings_requested = Signal(str)
    add_requested = Signal()
    locate_requested = Signal(str)
    send_requested = Signal(str, str)  # registration, a saved run's result.json
    cleanup_requested = Signal(str, str)
    space_requested = Signal(str)
    remove_requested = Signal(str)

    def __init__(self, registry, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.history = {}
        self.builds = {}    # key -> [(app_launch.Launchable, history row)], newest of each kind
        self.changes = {}   # key -> source_freshness.freshness(), None until read
        self.errors = {}
        self.running = {}
        self.queue = {}     # scheduler.queue_snapshot(), read with each history pass
        self.job = None
        self.results = Queue()
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.collect)
        # While a project records a run in progress (from any process), read again regularly.
        self.dots = {}  # colour -> QIcon; status dots are repainted on every update otherwise
        self.live_timer = QTimer(self)
        self.live_timer.setSingleShot(True)
        self.live_timer.setInterval(10000)
        self.live_timer.timeout.connect(self.refresh)
        # Runs started by the CLI, an agent or another window announce themselves (activity).
        self.signature = frozenset()
        self.watch_timer = QTimer(self)
        self.watch_timer.setInterval(2000)
        self.watch_timer.timeout.connect(self.watch)
        self.active_devices, self.active_results, self.reading_active = [], Queue(), False
        self.watched = 0
        self.notes, self.note_results, self.notes_read = {}, Queue(), None
        self.live_views = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        # Both panes draw their own borders: a narrow gutter with the grip is the divider.
        splitter.setHandleWidth(5)
        self.splitter = splitter
        layout.addWidget(splitter, 1)

        left = QWidget()
        side = QVBoxLayout(left)
        side.setContentsMargins(0, 0, 0, 0)
        side.addWidget(HeadingLabel('Projects', section=True))
        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('Find a project…')
        self.search.setAccessibleName('Find a project')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.apply_search)
        search_row.addWidget(self.search, 1)
        self.add_button = QToolButton()
        self.add_button.setText('+')
        self.add_button.setAccessibleName('Add project')
        self.add_button.setToolTip('Add project… · register another project checkout')
        self.add_button.clicked.connect(self.add_requested)
        search_row.addWidget(self.add_button)
        side.addLayout(search_row)
        self.projects = ProjectList()
        self.projects.setAccessibleName('Registered projects')
        self.projects.setStyleSheet('QTreeWidget::item { padding: 4px 2px; }')
        self.projects.currentItemChanged.connect(self.show_project)
        self.projects.itemActivated.connect(
            lambda item, _column: self.new_run_requested.emit(item.data(NAME_COLUMN, Qt.ItemDataRole.UserRole)))
        self.projects.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.projects.customContextMenuRequested.connect(self.project_menu)
        side.addWidget(self.projects, 1)
        splitter.addWidget(left)

        self.details = QWidget()
        body = QVBoxLayout(self.details)
        body.setContentsMargins(0, 0, 0, 0)
        heading = QHBoxLayout()
        titles = QVBoxLayout()
        self.title = HeadingLabel('')
        self.path = QLabel()
        self.path.setStyleSheet('color: palette(placeholder-text);')
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        titles.addWidget(self.title)
        titles.addWidget(self.path)
        heading.addLayout(titles, 1)
        self.settings_button = style_button(QPushButton('Project settings…'), 'quiet')
        self.settings_button.clicked.connect(lambda: self.settings_requested.emit(self.key()))
        self.locate_button = style_button(QPushButton('Locate checkout…'), 'quiet')
        self.locate_button.clicked.connect(lambda: self.locate_requested.emit(self.key()))
        self.new_run_button = style_button(QPushButton('New run…'), 'primary')
        self.new_run_button.setToolTip('Start a custom run or one from a saved preset')
        # Saved presets start a run in one click.
        self.preset_button = QToolButton()
        self.preset_button.setText('From preset')
        self.preset_button.setAccessibleName('New run from a saved preset')
        self.preset_button.setToolTip('Open a new run with one of this project’s saved presets')
        self.preset_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.preset_menu = QMenu(self.preset_button)
        self.preset_button.setMenu(self.preset_menu)
        self.preset_button.hide()  # kept for callers; New run… offers the presets
        self.new_run_menu = QMenu(self.new_run_button)
        self.new_run_button.setMenu(self.new_run_menu)
        # Registration actions for the project, not for any one run.
        self.more_button = QToolButton()
        self.more_button.setText('⋯')
        self.more_button.setAccessibleName('More actions for this project')
        self.more_button.setToolTip('Locate a moved checkout or remove the project from this list')
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more = QMenu(self.more_button)
        more.addAction('Locate moved checkout…', lambda: self.locate_requested.emit(self.key()))
        more.addSeparator()
        more.addAction('Remove from this list…', lambda: self.remove_requested.emit(self.key()))
        self.more_button.setMenu(more)
        for button in (self.locate_button, self.more_button, self.settings_button, self.new_run_button):
            heading.addWidget(button, alignment=Qt.AlignmentFlag.AlignTop)
        body.addLayout(heading)
        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.problem.setStyleSheet('color: palette(link);')
        body.addWidget(self.problem)


        self.latest = QFrame()
        self.latest.setObjectName('latestRun')
        self.latest.setStyleSheet('QFrame#latestRun { border: 1px solid palette(mid); border-radius: 8px; '
                                  'background: palette(base); }')
        card = QHBoxLayout(self.latest)
        card.setContentsMargins(14, 10, 14, 10)
        self.chip = QLabel()
        self.chip.setAccessibleName('Latest run outcome')
        card.addWidget(self.chip, alignment=Qt.AlignmentFlag.AlignTop)
        facts = QVBoxLayout()
        self.latest_title = QLabel()
        self.latest_title.setStyleSheet('font-weight: 600;')
        self.latest_facts = QLabel()
        self.latest_facts.setStyleSheet('color: palette(placeholder-text);')
        facts.addWidget(self.latest_title)
        facts.addWidget(self.latest_facts)
        card.addLayout(facts, 1)
        self.latest_open = QPushButton('Open')
        self.latest_open.setAccessibleName('Open the latest run')
        self.latest_open.clicked.connect(self.open_latest)
        card.addWidget(self.latest_open, alignment=Qt.AlignmentFlag.AlignVCenter)
        body.addSpacing(8)
        body.addWidget(self.latest)

        self.active_box = QFrame()
        active = QVBoxLayout(self.active_box)
        active.setContentsMargins(0, 8, 0, 0)
        active.addWidget(HeadingLabel('Open runs', section=True))
        self.active_list = QListWidget()
        self.active_list.setAccessibleName('Open runs for this project')
        self.active_list.setToolTip('Double-click to bring this run’s window to the front')
        self.active_list.itemActivated.connect(lambda item: self.open_run_requested.emit(item.data(Qt.ItemDataRole.UserRole)))
        active.addWidget(self.active_list)
        body.addWidget(self.active_box)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setAccessibleName('Expiry warnings')
        self.note.setStyleSheet('color: ' + DOT_COLOURS['awaiting_review'] + ';')
        self.note.hide()
        body.addWidget(self.note)

        self.devices_box = QFrame()
        running = QVBoxLayout(self.devices_box)
        running.setContentsMargins(0, 8, 0, 0)
        running.addWidget(HeadingLabel('Active simulators and emulators', section=True))
        self.device_list = QListWidget()
        self.device_list.setAccessibleName('Active simulators and emulators for this project')
        self.device_list.setToolTip('Click to watch its screen. Right-click for more.')
        self.device_list.itemClicked.connect(lambda item: self.watch_device(item.data(Qt.ItemDataRole.UserRole)))
        self.device_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.device_list.customContextMenuRequested.connect(self.active_menu)
        running.addWidget(self.device_list)
        body.addWidget(self.devices_box)

        history_row = QHBoxLayout()
        history_row.setContentsMargins(0, 8, 0, 0)
        history_row.addWidget(HeadingLabel('Run history', section=True), 1)
        # Icon-only, like the Logistics folder refresh.
        from PySide6.QtWidgets import QStyle
        self.refresh_button = QToolButton()
        self.refresh_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        self.refresh_button.setToolTip('Refresh run history')
        self.refresh_button.setAccessibleName('Refresh run history')
        self.refresh_button.setAutoRaise(True)
        self.refresh_button.clicked.connect(self.refresh)
        self.open_saved_button = QPushButton('Open selected run')
        self.open_saved_button.setEnabled(False)
        self.open_saved_button.clicked.connect(self.open_saved)
        self.cleanup_button = style_button(QPushButton('Clean up…'), 'quiet')
        self.cleanup_button.setToolTip('Review and remove saved runs, test results and builds for this project')
        self.cleanup_button.clicked.connect(lambda: self.cleanup_requested.emit(self.key(), ''))
        self.space_button = style_button(QPushButton('Disk space…'), 'quiet')
        self.space_button.setToolTip('See what this project takes on disk: checkout, Git, saved runs, tmp and '
                                     'simulators outside the checkout')
        self.space_button.clicked.connect(lambda: self.space_requested.emit(self.key()))
        self.builds_button = QToolButton()
        self.builds_button.setText('Open a build')
        self.builds_button.setAccessibleName('Open one of this project\'s latest builds')
        self.builds_button.setToolTip('The checkout\'s launch script for this computer, and the newest build of '
                                      'each kind in this project\'s saved runs: a Mac app, an iOS Simulator app, an APK…')
        self.builds_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.builds_menu = QMenu(self.builds_button)
        self.builds_menu.aboutToShow.connect(lambda: self.fill_build_menu(self.builds_menu, self.key()))
        self.builds_button.setMenu(self.builds_menu)
        self.builds_button.hide()
        history_row.addWidget(self.builds_button)
        history_row.addWidget(self.space_button)
        history_row.addWidget(self.cleanup_button)
        history_row.addWidget(self.refresh_button)
        self.open_saved_button.hide()  # double-click opens a run
        body.addLayout(history_row)
        self.history_view = RunHistoryView()
        self.history_view.tree.itemActivated.connect(self.open_saved)
        self.history_view.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.history_view.tree.customContextMenuRequested.connect(self.run_menu)
        self.history_view.tree.currentItemChanged.connect(
            lambda item, *_: self.open_saved_button.setEnabled(item is not None))
        body.addWidget(self.history_view, 1)
        # Builds open from a run's right-click menu; progress and outcome show here.
        self.launch_status = QLabel()
        self.launch_status.setWordWrap(True)
        self.launch_status.setTextFormat(Qt.TextFormat.PlainText)
        self.launch_status.setAccessibleName('Build launch status')
        self.launch_status.hide()
        body.addWidget(self.launch_status)
        from .launch_ui import LaunchController
        self.launcher = LaunchController(self, status=self.show_launch_status, error=self.show_launch_error)

        self.empty = QWidget()
        empty = QVBoxLayout(self.empty)
        empty.addStretch()
        welcome = HeadingLabel('Add your first project', section=True)
        welcome.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.addWidget(welcome)
        note = QLabel('Register a project checkout to check, build and deliver it from here.')
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        note.setWordWrap(True)
        empty.addWidget(note)
        first = style_button(QPushButton('Add project…'), 'primary')
        first.clicked.connect(self.add_requested)
        empty.addWidget(first, alignment=Qt.AlignmentFlag.AlignCenter)
        empty.addStretch()

        right = QWidget()
        stack = QVBoxLayout(right)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.addWidget(self.details)
        stack.addWidget(self.empty)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([380, 820])
        self.reload()

    def apply_search(self, *_):
        query = self.search.text().strip().casefold()
        projects = self.registry.read()['projects']
        for i in range(self.projects.count()):
            item = self.projects.item(i)
            row = projects.get(item.data(NAME_COLUMN, Qt.ItemDataRole.UserRole), {})
            item.setHidden(bool(query) and query not in (row.get('name', '') + ' ' + row.get('root', '')).casefold())
        current = self.projects.currentItem()
        if current is not None and current.isHidden():
            visible = next((self.projects.item(i) for i in range(self.projects.count())
                            if not self.projects.item(i).isHidden()), None)
            if visible is not None:
                self.projects.setCurrentItem(visible)

    def key(self):
        item = self.projects.currentItem()
        return item.data(NAME_COLUMN, Qt.ItemDataRole.UserRole) if item else ''

    def reload(self, selected=None):
        """Rebuild the project list from the registry and re-read saved runs."""
        data = self.registry.read()
        selected = selected or self.key() or data.get('selected')
        self.projects.blockSignals(True)
        self.projects.clear()
        for key, row in data['projects'].items():
            item = ProjectItem()
            item.setData(NAME_COLUMN, Qt.ItemDataRole.UserRole, key)
            item.setText(NAME_COLUMN, row.get('name', key))
            item.setToolTip(NAME_COLUMN, row['root'])
            self.projects.addItem(item)
            if key == selected:
                self.projects.setCurrentItem(item)
        if self.projects.currentItem() is None and self.projects.count():
            self.projects.setCurrentItem(self.projects.item(0))
        self.projects.blockSignals(False)
        self.apply_search()
        self.update_items()
        self.show_project()
        self.refresh()

    def refresh(self):
        keys = [self.projects.item(i).data(NAME_COLUMN, Qt.ItemDataRole.UserRole) for i in range(self.projects.count())]
        if self.job is not None:
            self.job.cancelled.set()
        self.history = {key: self.history.get(key) for key in keys}
        if not keys:
            return
        self.results = Queue()
        self.job = ReadProjects(self.registry, keys, self.results)
        self.timer.start()
        QThreadPool.globalInstance().start(self.job)

    def collect(self):
        changed = False
        while True:
            try:
                key, rows, error, builds, *changes = self.results.get_nowait()
            except Empty:
                break
            if key is None:
                self.queue, changed = rows, True
                continue
            self.history[key], changed = rows, True
            self.builds[key] = builds
            self.changes[key] = changes[0] if changes else None   # a reader that predates the column sends none
            if error:
                self.errors[key] = error
            else:
                self.errors.pop(key, None)
        if changed:
            self.update_items()
            self.show_project()
        if all(value is not None for value in self.history.values()):
            self.timer.stop()
            if any(live_count(rows) for rows in self.history.values()):
                self.live_timer.start()

    def watch(self):
        """Every two seconds while shown: notice runs started elsewhere, and what simulators run."""
        signature = live_signature()
        if signature != self.signature:
            self.signature = signature
            self.refresh()
        try:
            self.active_devices = self.active_results.get_nowait()
            self.reading_active = False
            self.show_active()
        except Empty:
            pass
        try:
            self.notes = self.note_results.get_nowait()
            self.show_notes()
        except Empty:
            pass
        # Dates move slowly: once the history is in, then every hour.
        if (not self.timer.isActive() and self.history and all(rows is not None for rows in self.history.values())
                and (self.notes_read is None or monotonic() - self.notes_read > 3600)):
            self.notes_read = monotonic()
            QThreadPool.globalInstance().start(ReadNotes(self.registry, dict(self.history), self.note_results))
        self.watched += 1
        if not self.reading_active and self.watched % 3 == 1:
            self.reading_active = True
            QThreadPool.globalInstance().start(ReadActive(self.registry, self.active_results))
        # An older Manager announces nothing: look at the saved runs themselves now and then.
        if self.watched % 15 == 0 and not self.live_timer.isActive() and not self.timer.isActive():
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.watch_timer.start()
        self.watch()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.watch_timer.stop()

    def show_notes(self):
        notes = self.notes.get(self.key()) or []
        self.note.setText('\n'.join(notes))
        self.note.setVisible(bool(notes))

    def show_active(self):
        key = self.key()
        rows = [row for row in self.active_devices if key in row['projects']]
        shown = [self.device_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.device_list.count())]
        if shown != rows:
            self.device_list.clear()
            for row in rows:
                item = QListWidgetItem(' · '.join(part for part in (
                    row['name'], row['system'] if row['system'] not in row['name'] else '',
                    'running ' + ', '.join(row['running']) if row['running'] else '', row['purpose']) if part))
                item.setData(Qt.ItemDataRole.UserRole, row)
                self.device_list.addItem(item)
            visible = min(len(rows), 4)
            self.device_list.setFixedHeight(max(1, visible) * max(self.device_list.sizeHintForRow(0), 20)
                                            + 2 * self.device_list.frameWidth() + 4)
        self.devices_box.setVisible(bool(rows))

    def watch_device(self, row):
        """Show the device's screen in a window of its own; a second click brings that window back."""
        from .live_view_ui import LiveView
        view = self.live_views.get(row['id'])
        if view is None:
            view = self.live_views[row['id']] = LiveView(row, self.window())
            view.destroyed.connect(lambda *_, key=row['id']: self.live_views.pop(key, None))
        view.show()
        view.raise_()
        view.activateWindow()

    def build_active_menu(self, row):
        menu = QMenu(self.device_list)
        menu.addAction('Watch its screen', lambda: self.watch_device(row))
        if row['kind'] == 'simulator':
            menu.addAction('Open in Simulator', lambda: self.open_simulator(row))
        return menu

    def open_simulator(self, row):
        from .running_devices import open_window
        try:
            open_window(row)
        except Exception as error:
            self.show_launch_error('Could not open the simulator', str(error))

    def active_menu(self, point):
        item = self.device_list.itemAt(point)
        if item is not None:
            menu = self.build_active_menu(item.data(Qt.ItemDataRole.UserRole))
            menu.exec(self.device_list.viewport().mapToGlobal(point))
            menu.deleteLater()

    def set_running(self, running):
        """running: {project key: [(label, state, view), ...]} for the window's open run tabs."""
        self.running = running
        self.update_items()
        self.show_project()

    def update_items(self):
        data = self.registry.read()['projects']
        for i in range(self.projects.count()):
            item = self.projects.item(i)
            key = item.data(NAME_COLUMN, Qt.ItemDataRole.UserRole)
            row = data.get(key, {})
            busy = [entry for entry in self.running.get(key, []) if entry[1] == 'Running']
            rows = self.history.get(key)
            top = headline(rows)
            unavailable = key in self.errors
            item.setText(NAME_COLUMN, row.get('name', key))
            item.setData(NAME_COLUMN, SORT_ROLE, row.get('name', key).casefold())
            success = last_success(rows)
            moment = moment_of(success)
            item.setText(SUCCESS_COLUMN, last_success_text(rows))
            item.setData(SUCCESS_COLUMN, SORT_ROLE, moment.timestamp() if moment else float('-inf'))
            item.setToolTip(SUCCESS_COLUMN, ' · '.join(part for part in (
                moment.astimezone().strftime('%Y-%m-%d %H:%M') if moment else '',
                success.get('operation', '') if success else '') if part) or 'No completed run yet')
            state = last_run_state(rows, bool(busy), unavailable)
            text = last_run_text(state, rows)
            # What the newest run waits for or runs now, or why it failed, from its record and the host line.
            activity, detail = describe(top, self.queue) if rows and not unavailable else ('', '')
            if rows and top.get('preparing'):
                text = 'Preparing · ' + (top.get('operation') or 'run')
            elif rows and top.get('status') in {'running', 'queued'} and top.get('live') is False:
                text, detail = 'Interrupted', 'The process that ran it is gone. Open the run to settle it.'
            elif activity and (state == shown(top) or state == 'running'
                               and top.get('status') in {'running', 'queued'}):
                text = compact(activity)
            else:
                detail = ''
            going = max(len(busy), live_count(rows))
            if going > 1:
                text += f' ({going})'
            changes = self.changes.get(key)
            item.setText(CHANGES_COLUMN, freshness_text(changes) if rows is not None else '')
            item.setData(CHANGES_COLUMN, SORT_ROLE, FRESHNESS_ORDER.get((changes or {}).get('state'), 5))
            item.setToolTip(CHANGES_COLUMN, freshness_tooltip(changes))
            # Amber when the newest changes were never built, as for anything else that needs a look.
            needs_build = (changes or {}).get('state') in {'behind', 'never'}
            item.setForeground(CHANGES_COLUMN, QColor(DOT_COLOURS['awaiting_review']) if needs_build
                               else self.projects.palette().text())
            item.setText(RESULT_COLUMN, text)
            item.setData(RESULT_COLUMN, SORT_ROLE, RESULT_ORDER.get(state, 1))
            item.setToolTip(RESULT_COLUMN, ('This checkout could not be read: ' + self.errors[key]) if unavailable else
                            '\n'.join(part for part in (' · '.join(part for part in (
                                top.get('operation', ''), ago(top.get('started_at', ''))) if part), detail)
                                if part) if rows else '')
            # A run whose steps all wait in the host line is grey, not the blue of working.
            # One that waits for someone to unlock a device is amber, like a run that needs approval.
            colour = (DOT_COLOURS['awaiting_review'] if rows and waiting_for_device(top) else
                      DOT_COLOURS[None] if detail and waiting_only(top, self.queue) else
                      DOT_COLOURS.get(state, DOT_COLOURS[None]))
            if colour not in self.dots:
                self.dots[colour] = dot(colour)
            item.setIcon(RESULT_COLUMN, self.dots[colour])

    def show_project(self, *_):
        key = self.key()
        has_project = bool(key)
        self.details.setVisible(has_project)
        self.empty.setVisible(not has_project)
        if not has_project:
            return
        row = self.registry.read()['projects'].get(key, {})
        self.title.setText(row.get('name', key))
        self.path.setText(row.get('root', ''))
        error = self.errors.get(key, '')
        self.problem.setText(('This checkout could not be read: ' + error) if error else '')
        self.problem.setVisible(bool(error))
        self.locate_button.setVisible(bool(error))
        self.active_list.clear()
        for label, state, view in self.running.get(key, []):
            item = QListWidgetItem(f'{label} · {state}')
            item.setData(Qt.ItemDataRole.UserRole, view)
            self.active_list.addItem(item)
        self.active_box.setVisible(self.active_list.count() > 0)
        rows_shown = min(self.active_list.count(), 4)
        self.active_list.setFixedHeight(max(1, rows_shown) * max(self.active_list.sizeHintForRow(0), 20)
                                        + 2 * self.active_list.frameWidth() + 4)
        self.show_active()
        self.show_notes()
        # A run still being prepared has nothing to open yet; the project list names it.
        rows = self.history.get(key)
        if rows is not None and any(row.get('preparing') for row in rows):
            rows = [row for row in rows if not row.get('preparing')]
        self.builds_button.setVisible(bool(self.builds.get(key)))
        self.update_quick(row)
        self.update_latest(rows)
        shown_key, shown_rows = getattr(self, 'shown', (None, None))
        if shown_key != key or shown_rows is not rows:
            self.history_view.set_rows(rows or [])
            self.shown = (key, rows)
        self.history_view.hint.setText('Reading saved runs…' if rows is None else
                                       'No saved runs yet. Start one with New run…' if not rows else
                                       'Double-click a run to open its results in a window.')
        self.open_saved_button.setEnabled(self.history_view.tree.currentItem() is not None)

    def open_latest(self):
        rows = [row for row in self.history.get(self.key()) or () if row.get('path')]
        if rows:
            self.saved_run_requested.emit(self.key(), rows[0]['path'])

    def update_quick(self, row):
        """New run…: a blank custom run, then the project's saved presets."""
        self.new_run_menu.clear()
        custom = self.new_run_menu.addAction('Custom run', lambda: self.new_run_requested.emit(self.key()))
        custom.setToolTip('Start from the project defaults and choose everything yourself')
        presets = list(row.get('presets', {}))
        if presets:
            self.new_run_menu.addSection('Saved presets')
            for name in presets:
                # "&&" shows a literal "&" from older names; new names cannot contain it.
                self.new_run_menu.addAction(name.replace('&', '&&'),
                                            lambda name=name: self.preset_run_requested.emit(self.key(), name))

    def update_latest(self, rows):
        if not rows:
            self.latest.hide()
            return
        from .workflow_presentation import format_elapsed_time
        row = rows[0]
        state = shown(row)
        self.chip.setText(OUTCOMES.get(state, state))
        self.chip.setToolTip(row.get('display_note') or '')
        self.chip.setProperty('outcome', state)
        self.style_chip()
        self.latest_title.setText('Latest run · ' + (row.get('operation') or 'Run'))
        runs, completed = success_rate(rows)
        parts = [ago(row.get('started_at', '')), format_elapsed_time(row.get('seconds')) if row.get('seconds') else '',
                 f'{completed} of {runs} completed in the last 30 days' if runs else '']
        self.latest_facts.setText(' · '.join(part for part in parts if part))
        self.latest.show()

    def style_chip(self):
        """Tint the outcome chip with the semantic colours of the current light or dark theme."""
        from .ui_components import status_colors
        tone = CHIP_TONES.get(self.chip.property('outcome'), 'muted')
        surface, text, border = status_colors(self, tone)
        self.chip.setStyleSheet(f'border-radius: 9px; padding: 2px 10px; color: {text}; background: {surface}; '
                                f'border: 1px solid {border}; font-weight: 600;')

    def changeEvent(self, event):
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        # The chip's colours are fixed per theme; pick them again after a light/dark switch.
        if event.type() == QEvent.Type.PaletteChange and self.chip.property('outcome') is not None:
            self.style_chip()

    def run_menu(self, point):
        tree = self.history_view.tree
        item = tree.itemAt(point)
        if item is None:
            return
        tree.setCurrentItem(item)
        menu = self.build_run_menu(item)
        menu.exec(tree.viewport().mapToGlobal(point))
        menu.deleteLater()

    def build_run_menu(self, item):
        """Open, show the folder, open one of the run's builds, or clean the run up."""
        tree = self.history_view.tree
        from pathlib import Path
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        folder = Path(item.data(0, Qt.ItemDataRole.UserRole)).parent
        menu = QMenu(tree)
        menu.addAction('Open', self.open_saved)
        menu.addAction('Show in Finder' if __import__('sys').platform == 'darwin' else 'Show folder',
                       lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))
        builds = self.run_builds(item.data(0, Qt.ItemDataRole.UserRole))
        if builds:
            menu.addSection('Open a build')
            self.launcher.add_menu_actions(menu, builds)
        menu.addSeparator()
        from .latest_install import device_packages
        result = item.data(0, Qt.ItemDataRole.UserRole)
        if device_packages(result):
            menu.addAction('Send to device…', lambda: self.send_requested.emit(self.key(), str(result)))
            menu.addSeparator()
        remove = menu.addAction('Clean up this run…', lambda: self.cleanup_requested.emit(self.key(), str(folder)))
        remove.setToolTip('Opens storage cleanup with this run selected; pinned, held and active runs are kept')
        running = item.data(0, Qt.ItemDataRole.UserRole + 1) in {'running', 'queued'}
        remove.setEnabled(not running)
        return menu

    def run_builds(self, result):
        """The builds a saved run retained (app_launch), or [] when its report is unreadable."""
        from .app_launch import cached_run_launchables
        try:
            return cached_run_launchables(result)
        except (OSError, ValueError):
            return []

    def fill_build_menu(self, menu, key):
        """The Open a build button's menu: the newest build of each kind, each with its run's age."""
        menu.clear()
        if not self.add_build_actions(menu, key):
            menu.addAction('No builds in recent runs').setEnabled(False)

    def project_menu(self, point):
        item = self.projects.itemAt(point)
        if item is None:
            return
        self.projects.setCurrentItem(item)
        menu = self.build_project_menu(item.data(NAME_COLUMN, Qt.ItemDataRole.UserRole))
        menu.exec(self.projects.viewport().mapToGlobal(point))
        menu.deleteLater()

    def build_project_menu(self, key):
        """Right-click on a project: start a run, its settings, or open its latest builds."""
        menu = QMenu(self.projects)
        menu.addAction('New run…', lambda: self.new_run_requested.emit(key))
        menu.addAction('Project settings…', lambda: self.settings_requested.emit(key))
        if self.builds.get(key):
            menu.addSection('Launch or open a build')
            self.add_build_actions(menu, key)
        return menu

    def add_build_actions(self, menu, key):
        """Add the project's newest build of each kind to menu; returns the actions."""
        pairs = self.builds.get(key) or []
        actions = self.launcher.add_menu_actions(menu, [item for item, _ in pairs])
        for action, (item, row) in zip(actions, pairs):
            when = ago(row.get('started_at', ''))
            if when:
                action.setText(action.text() + ' · ' + when)
            action.setToolTip(item.path + '\nRuns the checkout\'s current source, not a saved build.' if item.script
                              else (item.issue or item.name + ' from ' + item.step) + '\nRun: ' + str(row.get('path', '')))
        return actions

    def show_launch_status(self, text):
        self.launch_status.setText(text)
        self.launch_status.setVisible(bool(text))

    def show_launch_error(self, title, message):
        from .ui_components import show_error
        show_error(self.window() or self, title, message)

    def open_saved(self, *_):
        item = self.history_view.tree.currentItem()
        if item is not None:
            self.saved_run_requested.emit(self.key(), item.data(0, Qt.ItemDataRole.UserRole))

    def stop(self):
        if self.job is not None:
            self.job.cancelled.set()
        self.timer.stop()
        self.live_timer.stop()
        self.watch_timer.stop()
