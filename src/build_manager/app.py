# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Standalone project selector; trusted adapters remain in separate processes."""
from .adapter_sdk import supports
import argparse
from pathlib import Path
from dataclasses import dataclass


@dataclass(frozen=True)
class SavedRunRequest:
    key: str
    project: object


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--smoke-exit', action='store_true', help='Start and cleanly close the empty GUI for local acceptance')
    parser.add_argument('--registry', type=Path)
    args = parser.parse_args(argv)
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QTimer
    app = QApplication.instance() or QApplication([])
    from .manager_style import install_manager_style
    install_manager_style(app)
    from .registry import Registry
    from .application_settings_ui import apply_preferences
    from .registry import config_directory
    try:
        apply_preferences(app, (args.registry or config_directory()) / 'appearance.json')
    except (OSError, ValueError):
        pass
    from .manager_diagnostics import DiagnosticStore, DiagnosticUnavailable
    store = DiagnosticStore(args.registry or config_directory())
    session, pending, warning = None, [], ''
    try:
        session = store.start()
        session.install_hooks()
    except (DiagnosticUnavailable, OSError) as error:
        warning = str(error)
    try:
        pending = store.pending()
        warning = warning or store.warning
    except (DiagnosticUnavailable, OSError) as error:
        warning = warning or str(error)
    try:
        window = ManagerWindow(Registry(args.registry))
        window.show()
        from .diagnostics_ui import offer_manager_diagnostics
        offer_manager_diagnostics(window, store, pending, warning)
        if not args.smoke_exit:
            QTimer.singleShot(0, lambda: warn_without_disk_access(window))
        if args.smoke_exit:
            QTimer.singleShot(150,window.close)
        return app.exec()
    except Exception:
        if session is not None:
            import sys
            session.record_exception(*sys.exc_info())
        raise
    finally:
        if session is not None:
            try:
                session.close()
            except (DiagnosticUnavailable, OSError):
                # A failed diagnostic cleanup must not replace the app outcome.
                session.restore_hooks()


def warn_without_disk_access(parent):
    """Say once per launch when macOS keeps the Manager out of CoreDevice's install copies.

    The Manager assumes access. Without it, cleanup after device installs and in Bulk
    clean up leaves those copies, which grow by a full app per build and device.
    """
    from .coredevice_deltas import access_problem
    if not access_problem():
        return None
    box = QMessageBox(QMessageBox.Icon.Warning, 'Device install copies cannot be cleaned',
                      'macOS keeps the Manager out of the copies CoreDevice stashes after every '
                      'device install, so they keep growing.', QMessageBox.StandardButton.Ok, parent)
    box.setInformativeText('Give the app that starts the Manager, such as Terminal, Full Disk Access in '
                           'System Settings › Privacy & Security › Full Disk Access, then restart the Manager.')
    box.setWindowModality(Qt.WindowModality.WindowModal)
    box.open()
    return box


# Qt imports are isolated in this GUI-only module.
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QVBoxLayout, QWidget, QMenu, QToolButton, QGroupBox)
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from .bridge import ProjectBridge
from .ui import ManagerPanel
from .ui_components import style_button, install_font_refresh


_CURRENT_PROJECT = object()


def run_title(name, preset):
    return f'{name} ({preset or "Custom run"})'


class RunWindowCloser(QObject):
    """Asks ManagerWindow before a run window closes."""

    def __init__(self, manager):
        super().__init__(manager)
        self.manager = manager

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Close and not self.manager.close_run_window(watched):
            event.ignore()
            return True
        return False


class ManagerWindow(QWidget):
    def __init__(self,registry):
        super().__init__()
        from PySide6.QtWidgets import QApplication
        install_font_refresh(QApplication.instance())
        from PySide6.QtCore import Qt
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.registry,self.panel,self.active = registry,None,False
        self.run_workspace = None
        self.run_number = 0
        self.close_pending = False
        self.run_window_closer = RunWindowCloser(self)
        self.close_timer = QTimer(self)
        self.close_timer.setSingleShot(True)
        self.close_timer.timeout.connect(self.close)
        from .selection_persistence_ui import SelectionPersistence
        self.selection_store = SelectionPersistence(registry, self)
        self.selection_store.failed.connect(self.selection_save_failed)
        self.selection_store.settled.connect(self.recheck_close)
        self.setWindowTitle('Build Deployment Manager')
        self.resize(1200,850)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(10, 8, 10, 8)
        self.layout.setSpacing(6)
        self.root_layout = self.layout
        self.documentation_window = None
        self.diagnostic_store, self.diagnostic_records, self.diagnostic_warning = None, [], ''
        self.diagnostics_dialog = None
        # Storage and disk-space windows stay open beside the Manager: one per project and kind.
        self.tool_windows = {}
        self.quit_after_tool_windows = False
        self.install_manager_bar()
        self.retired_panels = []
        from commonUtils.ui.workspaces.workspace import Workspace
        from commonUtils.ui.workspaces.workspace_policy import WorkspacePolicy
        self.run_workspace = Workspace(self.create_run, self,
            dock_group=f'build-manager-{id(self)}', keep_one_tab=True,
            policy=WorkspacePolicy(allow_last_tab_detach=False),
            new_view=self.new_run_tab, setup_container=self.connect_run_workspace)
        self.connect_run_workspace(self.run_workspace)
        # Two places: Home lists projects, open runs and saved runs; Runs holds the run tabs.
        from PySide6.QtWidgets import QStackedWidget
        from .home_ui import HomeView
        self.home = HomeView(self.registry, self)
        self.home.new_run_requested.connect(lambda key: self.guarded(lambda: self.open_new_run(key)))
        self.home.preset_run_requested.connect(lambda key, name: self.guarded(lambda: self.open_preset_run(key, name)))
        self.home.saved_run_requested.connect(lambda key, path: self.guarded(lambda: self.open_saved_run(key, path)))
        self.home.open_run_requested.connect(self.show_run_view)
        self.home.settings_requested.connect(lambda key: self.guarded(lambda: self.open_home_settings(key)))
        self.home.add_requested.connect(self.add_from_home)
        self.home.space_requested.connect(lambda key: self.guarded(lambda: self.open_space(key)))
        self.home.cleanup_requested.connect(lambda key, run: self.guarded(lambda: self.open_cleanup(key, run)))
        self.home.send_requested.connect(lambda key, run: self.guarded(lambda: self.open_send_build(key, run, reveal=True)))
        self.home.locate_requested.connect(lambda key: self.guarded(lambda: self.locate_key(key)))
        self.home.remove_requested.connect(lambda key: self.guarded(lambda: self.remove_key(key)))
        # Home holds two tabs under the Manager bar: Projects and the shared test Devices.
        from PySide6.QtWidgets import QTabWidget
        from .devices_ui import DevicesView
        self.devices = DevicesView(self.registry, self)
        self.devices.settings_requested.connect(lambda: self.open_app_settings(page='Devices'))
        self.home_tabs = QTabWidget()
        self.home_tabs.setDocumentMode(True)
        self.home_tabs.setAccessibleName('Projects and devices')
        self.home_tabs.addTab(self.home, 'Projects')
        self.home_tabs.addTab(self.devices, 'Devices')
        self.home_tabs.setTabToolTip(0, 'Projects, open runs and run history')
        self.home_tabs.setTabToolTip(1, 'Test devices: the builds each project last installed and whether they can be reached')
        from .application_settings_ui import preferences_path
        from .notifications import Notifier
        self.notifier = Notifier(preferences_path(self).parent, self)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.home_tabs)
        self.pages.addWidget(self.run_workspace)
        self.root_layout.addWidget(self.pages, 1)
        self.run_workspace.add_view(self.registry.read().get('selected') or '')
        self.show_home()

    def show_home(self):
        self.pages.setCurrentIndex(0)
        self.home_button.setChecked(True)
        # Home has its own Add project; the bar keeps it for the run tabs.
        self.add_project_button.hide()
        self.update_home()

    def show_runs(self):
        self.pages.setCurrentIndex(1)
        self.runs_button.setChecked(True)
        self.add_project_button.show()

    def show_run_view(self, view):
        dock = next((dock for dock in self.run_workspace.all_docks if dock.widget() is view), None)
        if dock is None:
            return
        if dock.workspace.is_detached:
            window = dock.workspace.window()
            window.showNormal() if window.isMinimized() else window.show()
            window.raise_()
            window.activateWindow()
            dock.workspace._activate(dock)
            return
        dock.raise_()
        dock.workspace._activate(dock)
        self.show_runs()

    def open_run_window(self, view):
        """Move a run from the hidden run tabs into a window of its own, without a tab header."""
        from commonUtils.ui.workspaces.workspace_policy import WorkspacePolicy
        from commonUtils.ui.workspaces.workspace_window import WorkspaceWindow
        dock = next((dock for dock in self.run_workspace.docks if dock.widget() is view), None)
        if dock is None or not self.run_workspace.can_move_tab(dock):
            return None
        main = self.run_workspace
        window = WorkspaceWindow(main, allow_new_tabs=False, policy=WorkspacePolicy(
            allow_last_tab_detach=False, show_single_tab_in_detached=False))
        main.detached_windows.append(window)
        window.destroyed.connect(lambda: main.detached_windows.remove(window) if window in main.detached_windows else None)
        if not window.workspace.adopt(dock):
            window.deleteLater()
            return None
        # A run window is for this project only: its project actions live on Home.
        if hasattr(view, 'project_bar'):
            view.project_bar.hide()
        window.installEventFilter(self.run_window_closer)
        window.resize(self.size())
        window.show()
        window.raise_()
        window.update_title()
        return window

    def run_window_view(self, window):
        dock = window.workspace.active_dock if hasattr(window, 'workspace') else None
        return dock.widget() if dock is not None else None

    def close_run_window(self, window):
        """Whether a run window may close now. A running run keeps going hidden,
        listed under Open runs on Home; a changed draft asks before it is discarded."""
        if self.close_pending or self.run_workspace._closing:
            return True
        view = self.run_window_view(window)
        if view is None or not window.isVisible():
            # A hidden window is closed by the Manager itself once its run ends.
            return True
        if getattr(view, 'is_busy', False):
            window.hide()
            self.update_home()
            self.home.refresh()
            return False
        if self.draft_changed(view):
            box = QMessageBox(QMessageBox.Icon.Question, 'Discard this run?',
                              'It has not started. Closing discards the choices made in this window.',
                              parent=window)
            discard = box.addButton('Discard', QMessageBox.ButtonRole.DestructiveRole)
            box.addButton('Keep editing', QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(discard)
            box.exec()
            return box.clickedButton() is discard
        return True

    def draft_changed(self, view):
        """An unstarted run with work in it: a reviewed plan, an edited preset, or custom choices."""
        if getattr(view, 'is_retained_view', False) or getattr(view, 'result', None) is not None:
            return False
        if getattr(view, 'plan', None) is not None:
            return True
        configuration = getattr(view, 'configuration', None)
        if configuration is None:
            return False
        if view.preset_label() is not None:
            return configuration.preset_note.isVisible()
        return any(control.isChecked() for control in (*configuration.platform_checks.values(),
                                                        *configuration.destination_checks.values()))

    def hidden_run_finished(self, view, busy):
        """A run whose window was closed while it ran: close the window once it ends."""
        if busy:
            return
        def close():
            dock = next((dock for dock in self.run_workspace.all_docks if dock.widget() is view), None)
            if dock is None or not dock.workspace.is_detached or getattr(view, 'is_busy', False):
                return
            window = dock.workspace.window()
            if not window.isVisible():
                window.close()
                self.home.refresh()
        QTimer.singleShot(0, self, close)

    @staticmethod
    def run_can_outlive(panel):
        from PySide6.QtCore import QProcess
        process = getattr(panel, 'process', None)
        return (process is not None and process.state() != QProcess.ProcessState.NotRunning
                and not getattr(panel, 'preparing', False) and not getattr(panel, 'reviewing', False))

    def release_run(self, panel):
        """Let a run go on its own when the Manager quits: only its relay ends."""
        for signal in (panel.process.readyReadStandardOutput, panel.process.readyReadStandardError,
                       panel.process.finished, panel.process.errorOccurred):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        panel.is_busy = False
        panel.released_run = True

    def run_state(self, view):
        if getattr(view, 'is_busy', False):
            return 'Running'
        if getattr(view, 'is_retained_view', False):
            return 'Viewing results'
        if getattr(view, 'result', None) is not None:
            return 'Finished'
        if getattr(view, 'plan', None) is not None:
            return 'Plan ready'
        return 'Not started'

    def update_home(self):
        if not hasattr(self, 'home'):
            return
        running = {}
        docks = self.run_workspace.all_docks if self.run_workspace else []
        for dock in docks:
            view = dock.widget()
            # While the run tabs are not offered, only runs in their own windows are open.
            hidden = not dock.workspace.is_detached and self.runs_button.isHidden()
            if getattr(view, 'project', None) is not None and view.project_key and not hidden:
                running.setdefault(view.project_key, []).append((dock.windowTitle(), self.run_state(view), view))
        self.home.set_running(running)
        busy = sum(getattr(dock.widget(), 'is_busy', False) for dock in docks)
        self.runs_button.setText(f'Runs · {len(docks)}' + (f'  ● {busy} running' if busy else ''))

    def untouched(self, view):
        return (not getattr(view, 'is_busy', False) and not getattr(view, 'is_retained_view', False)
                and getattr(view, 'plan', None) is None and getattr(view, 'result', None) is None)

    def open_new_run(self, key, *, custom=True):
        """Open Choose work for a project: reuse its untouched tab, else replace an untouched
        draft, else add a tab. Returns the run view."""
        docks = self.run_workspace.all_docks
        view = next((dock.widget() for dock in docks if dock.widget().project_key == key
                     and dock.workspace.is_detached and self.untouched(dock.widget())
                     and not (custom and getattr(dock.widget(), 'preset_label', lambda: None)())), None)
        if view is None:
            self.vanilla_next_run = custom
            try:
                view = self.run_workspace.add_view(key)
            finally:
                self.vanilla_next_run = False
            if view is not None:
                self.open_run_window(view)
        if view is not None:
            if hasattr(view, 'stages'):
                view.stages.setCurrentIndex(0)
            self.show_run_view(view)
        return view

    def open_preset_run(self, key, name):
        view = self.open_new_run(key, custom=False)
        if view is not None and hasattr(view, 'preset_controller'):
            view.preset_controller.load_choice(('private', name))
        return view

    def open_saved_run(self, key, path):
        """Open a saved run's evidence in its own run tab."""
        for dock in self.run_workspace.all_docks:
            if getattr(dock.widget(), 'saved_history_path', None) == path:
                self.show_run_view(dock.widget())
                return dock.widget()
        from PySide6.QtWidgets import QTreeWidgetItem
        project = ProjectBridge(self.registry, key)
        panel = self.run_workspace.add_view(SavedRunRequest(key, project))
        if panel is None:
            return None
        panel.saved_history_path = path
        dock = next(d for d in self.run_workspace.all_docks if d.widget() is panel)
        dock.setWindowTitle(project.row.get('name', 'Project') + ' · Saved run')
        self.open_run_window(panel)
        item = QTreeWidgetItem()
        item.setData(0, Qt.ItemDataRole.UserRole, path)
        panel.open_history(item, in_tab=True)
        self.show_run_view(panel)
        return panel

    def open_send_build(self, key, run, panel=None, *, reveal=False):
        """Pick test devices for a saved run's build; Transfers then shows each install."""
        from .send_build_ui import SendBuildDialog
        dialog = SendBuildDialog(self.registry, key, run, (panel.window() if panel else None) or self)
        if dialog.exec():
            devices = dialog.chosen()
            self.devices.send_build(key, run, dialog.package(), devices)
            if reveal:
                self.home_tabs.setCurrentWidget(self.devices)
            elif panel is not None:
                panel.status.setText('Sending to ' + (dialog.names() if len(devices) < 3 else f'{len(devices)} devices')
                                     + '. Follow it in Home › Devices › Transfers.')
        dialog.deleteLater()

    def open_space(self, key):
        from .project_space import shared_locations
        from .registry import project_tools_directory
        from .space_ui import ProjectSpaceDialog
        from .test_storage import history_roots
        project = ProjectBridge(self.registry, key)
        outside = []
        identifier = getattr(project, 'descriptor', {}).get('project_id')
        if identifier:
            outside.append(('Project tools cache', project_tools_directory(identifier),
                            'Re-downloadable toolchains for this project; macOS may clear it'))
        outside += shared_locations()
        self.show_tool_window(('space', key), lambda: ProjectSpaceDialog(
            project.row.get('name', key), project.root, run_roots=history_roots(project),
            outside=outside, cleanup=lambda: self.open_cleanup(key), parent=self))

    def open_bulk_cleanup(self):
        """Every project's cleanable caches, build outputs and saved-run files, with one button to clean them all.

        The same window measures the Mac's iOS simulators by owner, read-only.
        """
        from .bulk_cleanup_ui import BulkCleanupDialog

        def create():
            dialog = BulkCleanupDialog(self.registry, self)
            dialog.cleanup_requested.connect(self.start_bulk_cleanup)
            dialog.set_cleanup_running(('bulk-cleanup-progress',) in self.tool_windows)
            return dialog
        return self.show_tool_window(('bulk-cleanup',), create)

    def start_bulk_cleanup(self, analyses, builds=True, evidence=True):
        from .bulk_cleanup_ui import BulkCleanupProgressDialog
        slot = ('bulk-cleanup-progress',)
        if slot in self.tool_windows:
            return self.show_tool_window(slot, None)

        def analysis():
            return self.tool_windows.get(('bulk-cleanup',))

        def finished():
            # The cleanup changed sizes: analyze again and refresh Home's storage figures.
            window = analysis()
            if window is not None:
                window.set_cleanup_running(False)
                window.reload()
            self.home.refresh()

        def closed():
            window = analysis()
            if window is not None and window.cleanup_running:
                window.set_cleanup_running(False)

        def create():
            dialog = BulkCleanupProgressDialog(self.registry, analyses, self, builds=builds, evidence=evidence)
            dialog.cleanup_finished.connect(finished)
            return dialog
        window = analysis()
        if window is not None:
            window.set_cleanup_running(True)
        return self.show_tool_window(slot, create, closed)

    def show_tool_window(self, slot, create, on_finished=None):
        """Show a non-modal project tool window, reusing an open one for the same slot.

        Storage review and cleanup can take minutes; the rest of the Manager stays usable.
        """
        window = self.tool_windows.get(slot)
        if window is not None:
            window.showNormal() if window.isMinimized() else window.show()
            window.raise_()
            window.activateWindow()
            return window
        if self.quit_after_tool_windows:
            return None
        window = self.tool_windows[slot] = create()
        window.setWindowModality(Qt.WindowModality.NonModal)

        def finished(*_):
            if self.tool_windows.get(slot) is window:
                del self.tool_windows[slot]
            if on_finished:
                on_finished()
            window.deleteLater()
            if self.quit_after_tool_windows and not self.tool_windows:
                QTimer.singleShot(0, self.close)
        window.finished.connect(finished)
        window.show()
        window.raise_()
        window.activateWindow()
        return window

    def close_tool_windows(self):
        """Ask open tool windows to close; False while one must finish a removal first."""
        for window in tuple(self.tool_windows.values()):
            window.close()
        return not self.tool_windows

    def locate_key(self, key):
        path = QFileDialog.getExistingDirectory(self, 'Locate moved project checkout')
        if path:
            def relocate():
                self.registry.locate(key, path)
                self.refresh()
            self.selection_store.after_flush(lambda: self.guarded(relocate))

    def remove_key(self, key):
        def busy():
            return any(dock.widget().project_key == key and getattr(dock.widget(), 'is_busy', False)
                       for dock in self.run_workspace.all_docks)
        if busy():
            self.show_status('This project has a run in progress. Wait for it to finish before removing it.')
            return
        name = self.registry.read()['projects'].get(key, {}).get('name', 'this project')
        if QMessageBox.question(self, f'Remove {name} from this list?',
                'The project folder, settings and saved results are kept. You can add it again later.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        def remove():
            if busy():
                raise ValueError('This project has a run in progress. Wait for it to finish before removing it.')
            # Close this project's idle run windows first.
            for dock in tuple(self.run_workspace.all_docks):
                if dock.widget().project_key == key and dock.workspace.is_detached:
                    dock.workspace.window().close()
            self.registry.remove(key)
            self.refresh()
        self.selection_store.after_flush(lambda: self.guarded(remove))

    def update_run_title(self, panel):
        if getattr(panel, 'is_retained_view', False):
            return
        dock = next((dock for dock in self.run_workspace.all_docks if dock.widget() is panel), None)
        if dock is None:
            return
        name = self.registry.read()['projects'].get(panel.project_key, {}).get('name', 'Project')
        panel.view_title = run_title(name, panel.preset_label())
        dock.setWindowTitle(panel.view_title)
        if dock.workspace.is_detached:
            dock.workspace.window().update_title()
        self.update_home()

    def open_cleanup(self, key, run=''):
        """Storage cleanup for a project from Home, optionally with one saved run selected."""
        from .storage_ui import StorageDialog
        window = self.tool_windows.get(('storage', key))
        if window is not None:
            if run:
                window.select_run(run)
            self.show_tool_window(('storage', key), None)
            return
        self.show_tool_window(('storage', key),
                              lambda: StorageDialog(ProjectBridge(self.registry, key), self, focus_run=run or None),
                              self.home.refresh)

    def open_home_settings(self, key):
        view = next((dock.widget() for dock in self.run_workspace.all_docks
                     if dock.widget().project_key == key and dock.widget().project is not None), None)
        if view is None:
            draft = next((dock.widget() for dock in self.run_workspace.docks if self.untouched(dock.widget())), None)
            if draft is not None:
                self.select(draft, selected=key)
                view = self.current_view
            else:
                view = self.run_workspace.add_view(key)
        if view is not None and view.project is not None:
            view.edit_settings()

    def add_from_home(self):
        from .project_setup_ui import AddProjectDialog
        dialog = AddProjectDialog(self)
        if dialog.exec():
            root, name = dialog.root, dialog.registration_name.text().strip() or None

            def register():
                key = self.registry.add(root, name=name)
                self.registry.select(key)
                self.refresh()
                self.home.reload(selected=key)
            self.selection_store.after_flush(lambda: self.guarded(register))

    def install_project_controls(self, view, key):
        view.project_key = key
        view.project_bar = QWidget()
        controls = view.controls = QHBoxLayout(view.project_bar)
        controls.setContentsMargins(0, 0, 0, 0)
        view.projects = QComboBox()
        view.projects.setMinimumContentsLength(18)
        view.projects.setMaximumWidth(460)
        view.projects.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        view.projects.setAccessibleName('Project for this run tab')
        controls.addWidget(view.projects, 1)
        controls.addStretch()
        view.project_settings = style_button(QPushButton('Project settings…'), 'quiet')
        view.project_settings.clicked.connect(lambda: self.open_project_settings(view))
        controls.addWidget(view.project_settings)
        view.more = QToolButton()
        view.more.setText('More')
        view.more.setAccessibleName('More actions for this project')
        view.more.setToolTip('Build storage and registration for this project. Connection checks and '
                             'project tooling are in Project settings.')
        menu = QMenu(view.more)
        view.menu_actions = {}
        for group in (
                [('Manage build storage…', lambda: self.guarded(lambda: self.open_cleanup(view.project_key))
                  if view.project and view.project_key else None)],
                [('Locate moved checkout…', lambda: self.locate(view)),
                 ('Remove registration', lambda: self.remove(view))]):
            if not group:
                continue
            if view.menu_actions:
                menu.addSeparator()
            for label, action in group:
                view.menu_actions[label] = menu.addAction(label, action)
        view.more.setMenu(menu)
        view.settings_actions = lambda: self.project_settings_actions(view)
        view.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        controls.addWidget(view.more)
        view.layout().insertWidget(0, view.project_bar)
        view.setup_card = QGroupBox('Project setup')
        setup = QHBoxLayout(view.setup_card)
        view.setup_summary = QLabel()
        view.setup_summary.setWordWrap(True)
        setup.addWidget(view.setup_summary, 1)
        view.setup_action = style_button(QPushButton('Add your first project…'), 'primary')
        view.setup_action.clicked.connect(lambda: self.next_setup_step(view))
        setup.addWidget(view.setup_action)
        view.layout().insertWidget(1, view.setup_card)
        view.projects.currentIndexChanged.connect(lambda *_: self.select(view))
        self.refresh_picker(view)
        self.update_setup(view)
        self.update_project_actions(view)

    def install_manager_bar(self):
        """Manager-wide actions live above the run tabs; each tab keeps only its project's actions."""
        from .application_settings_ui import ApplicationSettingsDialog
        self.manager_bar = QWidget()
        self.manager_bar.setObjectName('managerBar')
        # Local styles are refreshed when the application palette changes.
        self.manager_bar.setStyleSheet('QToolButton { color: palette(button-text); }')
        row = QHBoxLayout(self.manager_bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.diagnostic_notice = QPushButton()
        self.diagnostic_notice.setFlat(True)
        self.diagnostic_notice.setAccessibleName('Manager diagnostics notice')
        self.diagnostic_notice.clicked.connect(self.open_manager_diagnostics)
        self.diagnostic_notice.hide()
        from PySide6.QtWidgets import QButtonGroup
        self.home_button = QPushButton('Home')
        self.home_button.setToolTip('Projects, open runs and run history')
        self.runs_button = QPushButton('Runs')
        self.runs_button.setToolTip('Run tabs: choose work, review the plan and follow progress')
        self.page_buttons = QButtonGroup(self)
        for index, button in enumerate((self.home_button, self.runs_button)):
            button.setCheckable(True)
            button.setAccessibleName(button.text())
            self.page_buttons.addButton(button, index)
            row.addWidget(button)
        self.home_button.clicked.connect(self.show_home)
        self.runs_button.clicked.connect(self.show_runs)
        # Each run opens in its own window for now; the in-window run tabs stay
        # available (show_runs) but are not offered.
        self.home_button.hide()
        self.runs_button.hide()
        row.addWidget(self.diagnostic_notice)
        row.addStretch()
        self.add_project_button = style_button(QPushButton('Add project…'), 'quiet')
        self.add_project_button.setToolTip('Register another project checkout and open it in this tab')
        self.add_project_button.clicked.connect(lambda: self.add())
        row.addWidget(self.add_project_button)
        self.bulk_cleanup_button = style_button(QPushButton('Bulk clean up…'), 'quiet')
        self.bulk_cleanup_button.setAccessibleName('Bulk clean up every project')
        self.bulk_cleanup_button.setToolTip('Analyze every project for caches and build outputs, '
                                            'then clean them all up with progress')
        self.bulk_cleanup_button.clicked.connect(self.open_bulk_cleanup)
        row.addWidget(self.bulk_cleanup_button)
        self.manager_settings_button = QToolButton()
        self.manager_settings_button.setText('Manager settings…')
        self.manager_settings_button.setAccessibleName('Manager settings shared by every project')
        self.manager_settings_button.setToolTip('Text size, test workers, accounts and keys, test machines and devices '
                                                'shared by every project')
        self.manager_settings_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.manager_settings_button.clicked.connect(lambda: self.open_app_settings())
        menu = QMenu(self.manager_settings_button)
        self.manager_actions = {}
        for page in ApplicationSettingsDialog.PAGES:
            self.manager_actions[page + '…'] = menu.addAction(page + '…', lambda page=page: self.open_app_settings(page=page))
        menu.addSeparator()
        self.manager_actions['Manager diagnostics…'] = menu.addAction('Manager diagnostics…', self.open_manager_diagnostics)
        self.manager_settings_button.setMenu(menu)
        row.addWidget(self.manager_settings_button)
        self.help_button = QToolButton()
        self.help_button.setText('?')
        self.help_button.setAccessibleName('Build Deployment Manager documentation')
        self.help_button.setToolTip('Open user and developer documentation')
        self.help_button.clicked.connect(self.open_documentation)
        row.addWidget(self.help_button)
        self.add_project = self.add_project_button
        self.app_settings = self.manager_settings_button
        QShortcut(QKeySequence(QKeySequence.StandardKey.Preferences), self, activated=lambda: self.open_app_settings())
        self.root_layout.addWidget(self.manager_bar)
        self.update_diagnostic_notice()

    def set_manager_diagnostics(self, store, records, warning=''):
        self.diagnostic_store, self.diagnostic_records, self.diagnostic_warning = store, list(records), warning
        self.update_diagnostic_notice()

    def update_diagnostic_notice(self):
        records = self.diagnostic_records
        errors = [row for row in records if row.get('state') == 'error']
        action = self.manager_actions['Manager diagnostics…']
        action.setText(f'Manager diagnostics ({len(records)})…' if records else 'Manager diagnostics…')
        action.setEnabled(self.diagnostic_store is not None or bool(self.diagnostic_warning))
        # Sessions that were only force-quit or cut off by a restart carry no cause, so they
        # stay in the menu; an actual Manager error or unreadable storage earns a notice.
        if errors:
            text = ('⚠ The Manager hit an error in an earlier session · Review…' if len(errors) == 1 else
                    f'⚠ The Manager hit errors in {len(errors)} earlier sessions · Review…')
        elif self.diagnostic_warning:
            text = '⚠ ' + self.diagnostic_warning.split('. ')[0].rstrip('.') + ' · Review…'
        else:
            text = ''
        self.diagnostic_notice.setText(text)
        self.diagnostic_notice.setVisible(bool(text))

    def open_manager_diagnostics(self):
        from .diagnostics_ui import ManagerDiagnosticsDialog
        if self.diagnostics_dialog is not None:
            self.diagnostics_dialog.raise_()
            self.diagnostics_dialog.activateWindow()
            return
        dialog = self.diagnostics_dialog = ManagerDiagnosticsDialog(
            self.diagnostic_store, self.diagnostic_records, self.diagnostic_warning, self)
        def finished(*_):
            self.diagnostics_dialog = None
            self.diagnostic_records = list(dialog.records)
            self.update_diagnostic_notice()
        dialog.changed.connect(lambda: (setattr(self, 'diagnostic_records', list(dialog.records)),
                                        self.update_diagnostic_notice()))
        dialog.finished.connect(finished)
        dialog.open()

    def refresh_picker(self, view):
        data = self.registry.read()
        picker = view.projects
        picker.blockSignals(True)
        picker.clear()
        names = [row['name'] for row in data['projects'].values()]
        for key, row in data['projects'].items():
            label = row['name'] + (' · ' + row['root'] if names.count(row['name']) > 1 else '')
            picker.addItem(label, key)
            picker.setItemData(picker.count() - 1, row['root'], Qt.ItemDataRole.ToolTipRole)
        if view.project_key and view.project_key not in data['projects']:
            picker.addItem(view.project_key + ' · not registered', view.project_key)
        picker.setCurrentIndex(picker.findData(view.project_key))
        picker.blockSignals(False)
        picker.setToolTip(picker.itemData(picker.currentIndex(), Qt.ItemDataRole.ToolTipRole) or '')

    def new_run_tab(self, workspace):
        if self.close_pending:
            return None
        source = workspace.active_view
        key = source.project_key if source is not None else self.registry.read().get('selected')
        return workspace.add_view(key or '')

    def open_documentation(self):
        from commonUtils.ui.document_host import show_document
        from commonUtils.ui.markdown import open_markdown
        if self.documentation_window is None:
            directory = Path(__file__).resolve().parents[2] / 'docs'
            self.documentation_window = open_markdown(directory / 'docs.md', parent=self,
                                                       directory=directory)
            self.documentation_window.destroyed.connect(
                lambda: setattr(self, 'documentation_window', None))
        else:
            show_document(self.documentation_window)

    def open_app_settings(self, view=None, page='General'):
        from .application_settings_ui import ApplicationSettingsDialog
        view = view or self.current_view
        if ApplicationSettingsDialog(view.project, view.window(),
                directory=getattr(self.registry, 'directory', None), page=page).exec():
            if hasattr(self, 'devices'):
                self.devices.refresh()
            # Shared accounts, machines and devices can feed any project, so every idle plan is stale.
            for dock in self.run_workspace.all_docks:
                other = dock.widget()
                if (other.project is not None and not getattr(other, 'is_busy', False)
                        and not getattr(other, 'is_retained_view', False)):
                    other.invalidate(persist=False)

    def open_project_settings(self, view=None):
        view = view or self.current_view
        if view.project is not None:
            view.edit_settings()

    def project_settings_actions(self, view):
        """Maintenance shown in Project settings because it acts on what those settings point at."""
        actions = {}
        if (view.project is not None and supports(view.project, 'verification')
                and not getattr(view, 'is_retained_view', False)):
            actions['Test connections…'] = (view.request_connection_check_plan,
                'Read-only check that the saved keys and logins reach their services. '
                'Prepares a plan in this tab; nothing is built or uploaded.')
        if view.project is not None and supports(view.project, 'tooling_status'):
            actions['Project tooling…'] = (lambda: self.open_project_tooling(view),
                "Check or repair this project's own interpreters and pinned tools.")
        return actions

    def open_project_tooling(self, view=None):
        view = view or self.current_view
        if view.project is None or not supports(view.project, 'tooling_status'):
            return
        from .tooling_ui import ProjectToolingDialog
        dialog = ProjectToolingDialog(view.project, view.window())
        dialog.exec()
        updated = dialog.was_updated
        dialog.deleteLater()
        if updated:
            self.refresh(view=view, force=True)

    def guarded(self, action, view=None):
        try:
            return action()
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            self.show_status(str(error), view, error=error, title='Action failed')

    def show_status(self, text, view=None, *, error=None, title=''):
        """Footer text; with an exception, also the error popup and its traceback."""
        from shiboken6 import isValid
        if view is not None and not isValid(view):
            view = None
        if view is None and error is None and hasattr(self, 'home') and self.pages.currentWidget() is self.home_tabs:
            # Home has no footer; say it where the person is looking.
            QMessageBox.information(self, title or 'Build Deployment Manager', text)
            return
        view = view or self.current_view
        redact = view.redact if hasattr(view, 'redact') else (lambda value: value)
        view.status.setText(redact(text))
        view.status.show()
        if error is not None:
            from .ui_components import error_details, show_error
            show_error(self, title or 'Action failed', redact(text), redact(error_details(error)))

    def refresh(self, *, view=None, selected=_CURRENT_PROJECT, force=False):
        for dock in self.run_workspace.all_docks:
            self.refresh_picker(dock.widget())
        if view is not None:
            self.select(view, selected=selected, force=force)
        else:
            self.update_setup(self.current_view)
        if hasattr(self, 'home'):
            self.home.reload()

    def select(self, view=None, *, selected=_CURRENT_PROJECT, force=False):
        view = view or self.current_view
        if self.close_pending:
            return
        key = view.projects.currentData() if selected is _CURRENT_PROJECT else selected
        if getattr(view, 'is_busy', False):
            self.refresh_picker(view)
            return
        if key == view.project_key and not force:
            return
        try:
            replacement = self.create_run(key, run_number=view.run_number)
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            self.refresh_picker(view)
            self.show_status('Could not open project: ' + str(error), view, error=error, title='Project could not open')
            return
        dock = next((dock for dock in self.run_workspace.all_docks if dock.widget() is view), None)
        if dock is None:
            replacement.close()
            replacement.deleteLater()
            return
        # Retire only this idle view. The existing dock retains its position,
        # detached window and sibling tabs; its replacement owns a fresh session.
        if hasattr(view, 'idle'):
            view.idle.disconnect()
            view.idle.connect(self.recheck_close)
        view.hide()
        dock.setWidget(replacement)
        view.setParent(self)
        view.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.retired_panels.append(view)
        view.destroyed.connect(lambda: self.retired_panels.remove(view) if view in self.retired_panels else None)
        view.close()
        replacement.setProperty('workspaceView', True)
        replacement.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        if hasattr(replacement, 'idle'):
            replacement.idle.connect(lambda: dock.workspace._retry_view_close(dock))
        dock.setWindowTitle(replacement.view_title)
        replacement.show()
        self.activate_run(replacement)
        if key:
            self.selection_store.after_flush(lambda: self.guarded(lambda: self.registry.select(key), replacement))
        self.set_active(False)

    def connect_run_workspace(self, workspace):
        workspace.active_changed.connect(self.activate_run)
        workspace.tabs_changed.connect(self.run_tabs_changed)

    def run_tabs_changed(self):
        docks = self.run_workspace.all_docks if self.run_workspace else []
        if docks and getattr(self, 'current_view', None) not in [dock.widget() for dock in docks]:
            dock = self.run_workspace.active_dock
            self.activate_run((dock if dock in docks else docks[0]).widget())
        self.set_active(False)
        if hasattr(self, 'home'):
            # A finished run adds a saved record; read again when tabs change.
            self.home.refresh()

    def create_run(self, key=None, *, run_number=None):
        supplied_project = key.project if isinstance(key, SavedRunRequest) else None
        if supplied_project is not None:
            key = key.key
        if key is None and run_number is None and self.panel is not None:
            key = self.panel.project_key
        key = key or None
        replacing = run_number is not None
        if run_number is None:
            self.run_number += 1
            run_number = self.run_number
        project, load_error = None, ''
        if key:
            try:
                project = supplied_project or ProjectBridge(self.registry, key)
            except (OSError, ValueError, RuntimeError, KeyError) as error:
                if replacing:
                    raise
                load_error = str(error)
        if project is not None:
            panel = ManagerPanel(project, self)
            panel.is_retained_view = supplied_project is not None
            panel.app_settings.hide()
            panel.identity.hide()
            panel.settings.hide()
            panel.applying_preset = True
            try:
                # A custom run from Home starts from the project's defaults, not the last choices.
                if not getattr(self, 'vanilla_next_run', False):
                    panel.configuration.restore_choices(self.selection_store.choices(key, project.row.get('selections', {})))
            finally:
                panel.applying_preset = False
                self.vanilla_next_run = False
            if supplied_project is None:
                panel.selection_changed.connect(lambda choices: self.selection_store.submit(key, choices))
            self.install_presets(key, panel)
            panel.busy_changed.connect(self.set_active)
            panel.busy_changed.connect(lambda busy, panel=panel: self.hidden_run_finished(panel, busy))
            panel.busy_changed.connect(self.recheck_close)
            panel.history_in_tabs = True
            panel.retained_run_requested.connect(lambda item: self.open_retained_run(item, panel))
            # Run history lives on Home, beside the project, not inside a run tab.
            panel.past_runs.hide()
            panel.idle.connect(self.recheck_close)
            panel.settings_saved.connect(lambda: self.project_settings_saved(panel))
            panel.send_requested.connect(lambda run: self.guarded(lambda: self.open_send_build(key, run, panel)))
        else:
            panel = QWidget(self)
            QVBoxLayout(panel)
            panel.project = None
            panel.project_error = load_error
            panel.prepare_close = lambda: True
            panel.status = QLabel('')
            panel.status.setWordWrap(True)
            panel.layout().addWidget(panel.status)
            empty = QLabel('Review and run your project’s checks, builds and deliveries.\n'
                'Adding a checkout lets its local tools prepare plans; execution still requires Start.')
            empty.setWordWrap(True)
            panel.layout().addWidget(empty)
            panel.layout().addStretch()
        panel.run_number = run_number
        name = self.registry.read()['projects'].get(key, {}).get('name', 'New project')
        # Titled by project and preset, e.g. "Logistics (Full Testing, Release and Build)".
        panel.view_title = run_title(name, getattr(panel, 'preset_label', lambda: None)())
        if hasattr(panel, 'preset_controller'):
            panel.preset_title_changed = lambda: self.update_run_title(panel)
        self.install_project_controls(panel, key)
        return panel

    def open_retained_run(self, item, source=None):
        if self.close_pending:
            return
        source = source or self.panel
        dock = next((dock for dock in self.run_workspace.all_docks if dock.widget() is source), None)
        workspace = dock.workspace if dock is not None else self.run_workspace
        path = item.data(0, Qt.ItemDataRole.UserRole)
        for saved_dock in self.run_workspace.all_docks:
            if getattr(saved_dock.widget(), 'saved_history_path', None) == path:
                saved_dock.raise_()
                saved_dock.workspace._activate(saved_dock)
                return
        panel = workspace.add_view(SavedRunRequest(source.project_key, source.project))
        if panel is not None:
            panel.saved_history_path = path
            def return_to_run():
                if dock in self.run_workspace.all_docks:
                    dock.raise_()
                    dock.workspace._activate(dock)
                    source.return_to_current_run()
                else:
                    panel.status.setText('The current run tab was closed. Use + to open a new run.')
            panel.saved_run_origin = return_to_run
            panel.current_run.setText('Back to current run')
            panel.current_run.show()
            saved_dock = next(d for d in workspace.docks if d.widget() is panel)
            saved_dock.setWindowTitle(getattr(source.project, 'row', {}).get('name', 'Project') + ' · Saved evidence')
            panel.open_history(item, in_tab=True)

    def activate_run(self, view):
        if view is None:
            return
        self.current_view = view
        self.panel = view if view.project is not None else None
        for name in ('controls', 'projects', 'project_settings', 'more', 'menu_actions',
                     'setup_card', 'setup_summary', 'setup_action', 'status'):
            setattr(self, name, getattr(view, name))
        self.buttons = [view.project_settings, view.more]
        if self.panel is not None:
            self.saved_presets = view.saved_presets
            self.preset_actions = view.preset_actions
            self.preset_menu = view.preset_menu
        self.set_active(False)

    def install_presets(self, key, panel):
        panel.preset_controller.bind_registry(self.registry, key, self.guarded, self.selection_store.after_flush, self)

    def project_settings_saved(self, origin):
        for dock in self.run_workspace.all_docks:
            view = dock.widget()
            if view is not origin and view.project_key == origin.project_key and view.project is not None:
                view.invalidate(persist=False)
        self.show_status('Project settings saved. Review a fresh plan before running.', origin)

    def update_setup(self, view=None):
        view = view or self.current_view
        view.setup_card.hide()
        if view.project is None:
            view.setup_card.show()
            error = getattr(view, 'project_error', '')
            view.setup_summary.setText('Could not open this project: ' + error if error else
                'Add a project to this run tab. Other tabs keep their own project and choices.')
            view.setup_action.setText('Locate moved checkout…' if error else 'Add your first project…')
            return
        if getattr(view, 'is_retained_view', False):
            return
        row, descriptor = ((view.project.row, view.project.descriptor) if hasattr(view.project, 'descriptor')
                           else self.registry.resolve(view.project_key))
        from .onboarding import readiness
        ready = readiness(row['root'], descriptor)
        if not ready['ready'] or ready.get('unavailable'):
            # A partly ready project still runs; the card names what cannot.
            view.setup_card.show()
            view.setup_summary.setText(ready['message'])
            view.setup_action.setText('View setup instructions…')

    def next_setup_step(self, view=None):
        view = view or self.current_view
        if view.project is None:
            self.locate(view) if view.project_key else self.add(view)
            return
        from .project_setup_ui import interpreter_path
        row, descriptor = self.registry.resolve(view.project_key)
        python = interpreter_path(row['root'], descriptor)
        from .onboarding import readiness
        ready = readiness(row['root'], descriptor)
        if ready['ready'] and ready.get('unavailable'):
            QMessageBox.information(view.window(), 'Some operations cannot run',
                f"Project: {descriptor['name']}\nFolder: {row['root']}\n\n" + ready['message']
                + '\nInstall or restore those executables to run these operations; the others run as usual.')
        elif not ready['ready']:
            QMessageBox.information(view.window(), 'Set up this project’s environment',
                f"Project: {descriptor['name']}\nFolder: {row['root']}\nExpected Python: {python}\n\n"
                + ready['message'] + '\nFollow this project’s installation guide to repair its environment and adapter. '
                'Keep its dependencies separate from the manager. Then open Project settings again.')
        else:
            view.edit_settings()

    def update_project_actions(self, view):
        busy = getattr(view, 'is_busy', False)
        available = bool(view.project_key)
        view.projects.setEnabled(not busy and not getattr(view, 'is_retained_view', False))
        view.more.setEnabled(not busy)
        view.setup_action.setEnabled(not busy)
        view.project_settings.setEnabled(not busy and view.project is not None)
        for label in ('Locate moved checkout…', 'Remove registration'):
            view.menu_actions[label].setEnabled(available and not busy)
        view.menu_actions['Manage build storage…'].setEnabled(not busy and view.project is not None)

    def set_active(self, value):
        docks = self.run_workspace.all_docks if self.run_workspace else []
        self.active = any(getattr(dock.widget(), 'is_busy', False) for dock in docks)
        for dock in docks:
            self.update_project_actions(dock.widget())
        self.update_home()

    def add(self, view=None):
        view = view or self.current_view
        from .project_setup_ui import AddProjectDialog
        dialog = AddProjectDialog(view.window())
        if dialog.exec():
            root, name = dialog.root, dialog.registration_name.text().strip() or None
            def register():
                key = self.registry.add(root, name=name)
                self.registry.select(key)
                if getattr(view, 'is_busy', False):
                    # Never swap a running tab's project; open the new one beside it.
                    self.refresh()
                    self.run_workspace.add_view(key)
                else:
                    self.refresh(view=view, selected=key)
            self.selection_store.after_flush(lambda: self.guarded(register, view))

    def locate(self, view=None):
        view = view or self.current_view
        path = QFileDialog.getExistingDirectory(view.window(), 'Locate moved project checkout')
        if path:
            key = view.project_key
            def relocate():
                self.registry.locate(key, path)
                self.refresh(view=view, selected=key, force=True)
            self.selection_store.after_flush(lambda: self.guarded(relocate, view))

    def accounts(self, view=None):
        # Accounts are Manager-wide; project settings pick from them.
        self.open_app_settings(view, page='Accounts')

    def remove(self, view=None):
        view = view or self.current_view
        key = view.project_key
        if any(dock.widget().project_key == key and getattr(dock.widget(), 'is_busy', False) for dock in self.run_workspace.all_docks):
            self.show_status('This project is running in another tab. Wait before removing its registration.', view)
            return
        if key and QMessageBox.question(view.window(), 'Remove project from this list?',
                'The project folder, settings and saved results will be kept. You can add it again later.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            def remove():
                if any(dock.widget().project_key == key and getattr(dock.widget(), 'is_busy', False)
                       for dock in self.run_workspace.all_docks):
                    raise ValueError('This project is running in another tab. Wait before removing its registration.')
                self.registry.remove(key)
                self.refresh(view=view, selected=self.registry.read().get('selected'))
            self.selection_store.after_flush(lambda: self.guarded(remove, view))

    def test_machines(self, view=None):
        self.open_app_settings(view, page='Test machines')

    def recheck_close(self, *_):
        if self.close_pending:
            self.close_timer.start(0)

    def set_close_pending(self, pending):
        self.close_pending = pending
        self.setEnabled(not pending)
        if self.run_workspace is not None:
            for dock in self.run_workspace.all_docks:
                dock.widget().close_requested = pending
            for window in self.run_workspace.detached_windows:
                window.setEnabled(not pending)

    def selection_save_failed(self, message):
        if self.close_pending:
            self.close_timer.stop()
            self.set_close_pending(False)
            message += ' The window remains open.'
        self.show_status(message)

    def closeEvent(self,event):
        if self.tool_windows and not self.close_tool_windows():
            # Quit once a storage window that agreed to stop finishes its current removal.
            # That window shows its own stopping progress.
            self.quit_after_tool_windows = all(getattr(window, 'close_requested', False)
                                               for window in self.tool_windows.values())
            event.ignore()
            return
        self.quit_after_tool_windows = False
        busy_panels = [dock.widget() for dock in self.run_workspace.all_docks
                       if getattr(dock.widget(), 'is_busy', False)] if self.run_workspace else []
        if busy_panels and not self.close_pending:
            # Runs are separate processes, like ones started from the command line:
            # they can keep going after the Manager quits. Plan preparation runs
            # inside the Manager and is cancelled.
            runs = [panel for panel in busy_panels if self.run_can_outlive(panel)]
            if not runs:
                if QMessageBox.question(self, 'Cancel work and quit?',
                        'A plan is being prepared. Quitting cancels it and finishes its cleanup first.',
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                    self.set_close_pending(True)
                    for panel in busy_panels:
                        panel.cancel_operation()
                    self.recheck_close()
                event.ignore()
                return
            count = len(runs)
            box = QMessageBox(QMessageBox.Icon.Question, 'Quit while work is running?', '', parent=self)
            box.setText(f'{count} run{"s are" if count != 1 else " is"} still going, including any whose '
                        'window you closed.')
            box.setInformativeText('They keep running after you quit. Open the Manager again to follow '
                                   'them from Home.' + (' Plans being prepared are cancelled.'
                                                        if count < len(busy_panels) else ''))
            keep = box.addButton('Quit and keep running', QMessageBox.ButtonRole.AcceptRole)
            stop = box.addButton('Stop runs and quit', QMessageBox.ButtonRole.DestructiveRole)
            box.setDefaultButton(keep)
            box.addButton('Don’t quit', QMessageBox.ButtonRole.RejectRole)
            box.exec()
            choice = box.clickedButton()
            if choice is keep:
                for panel in runs:
                    self.release_run(panel)
                others = [panel for panel in busy_panels if panel not in runs]
                if not others:
                    return self.closeEvent(event)
                self.set_close_pending(True)
                for panel in others:
                    panel.cancel_operation()
                self.recheck_close()
            elif choice is stop:
                self.set_close_pending(True)
                for panel in busy_panels:
                    panel.cancel_operation()
                self.recheck_close()
            event.ignore()
            return
        if busy_panels:
            event.ignore()
            return
        if hasattr(self, 'home'):
            self.home.stop()
        if hasattr(self, 'devices'):
            self.devices.stop()
        if self.selection_store.unsaved:
            choice = QMessageBox.question(self, 'Run choices were not saved',
                'Retry saving, close without the unsaved run choices, or keep the window open?',
                QMessageBox.StandardButton.Retry | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Retry)
            if choice == QMessageBox.StandardButton.Cancel:
                self.set_close_pending(False)
                event.ignore()
                return
            if choice == QMessageBox.StandardButton.Discard:
                self.selection_store.discard_unsaved()
            else:
                self.selection_store.flush(retry=True)
        if not self.close_pending:
            self.set_close_pending(True)
        if not self.selection_store.flush():
            event.ignore()
            return
        if self.retired_panels:
            self.close_pending = True
            if not all(panel.prepare_close() for panel in tuple(self.retired_panels)):
                event.ignore()
                return
        if self.run_workspace is not None:
            self.close_pending = True
            if not self.run_workspace.prepare_close():
                event.ignore()
                return
            for window in tuple(self.run_workspace.detached_windows):
                for dock in tuple(window.workspace.docks):
                    dock.close()
                window.close()
        event.accept()
