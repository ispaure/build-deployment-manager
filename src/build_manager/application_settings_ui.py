# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Manager settings: preferences plus the accounts, machines and devices every project shares."""
from pathlib import Path
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (QCheckBox, QApplication, QDialog, QDialogButtonBox, QFormLayout,
    QLabel, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget)
from .profiles import load_profile, save_profile
from .ui_components import style_dialog_buttons, install_font_refresh, style_utilities
from .registry import config_directory


def preferences_path(project=None):
    registry = getattr(project, 'registry', None)
    return Path(getattr(registry, 'directory', config_directory())) / 'appearance.json'


def apply_preferences(app, path):
    from .palette_ui import install_palette_refresh
    install_palette_refresh(app)
    install_font_refresh(app)
    values = load_profile(path)
    size = values.get('text_size', 0)
    if type(size) is not int or not 0 <= size <= 28:
        raise ValueError('Text size must be between 0 and 28.')
    if not hasattr(app, '_manager_default_font'):
        app._manager_default_font = QFont(app.font())
    font = QFont(app._manager_default_font)
    if size:
        font.setPointSize(size)
    app.setFont(font)


class ApplicationSettingsDialog(QDialog):
    PAGES = ('General', 'Accounts', 'Test machines', 'Devices', 'Apple signing')

    def __init__(self, project=None, parent=None, *, directory=None, worker_directory=None, page='General'):
        super().__init__(parent)
        self.setWindowTitle('Manager settings')
        self.resize(760, 520)
        self.path = Path(directory) / 'appearance.json' if directory is not None else preferences_path(project)
        from .test_workers import resource_directory, limits
        self.worker_directory = resource_directory(worker_directory)
        outer = QVBoxLayout(self)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        general = QWidget()
        self.tabs.addTab(general, 'General')
        from .manager_settings_ui import shared_pages
        for label, widget in shared_pages(self.path.parent):
            self.tabs.addTab(widget, label)
        self.tabs.setCurrentIndex(self.PAGES.index(page) if page in self.PAGES else 0)
        layout = QVBoxLayout(general)
        intro = QLabel('Settings here apply to every project. Appearance applies to all projects. Test worker limits are shared by all Manager runs on this computer; projects choose which tests can overlap.')
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.size = QSpinBox()
        self.size.setRange(0, 28)
        self.size.setSpecialValueText('System default')
        self.size.setSuffix(' pt')
        form.addRow('Text size', self.size)
        self.platform_workers = QSpinBox()
        self.platform_workers.setRange(1, 8)
        self.host_workers = QSpinBox()
        self.host_workers.setRange(1, 64)
        form.addRow('Test workers per platform', self.platform_workers)
        form.addRow('Test workers on this computer', self.host_workers)
        self.platform_workers.setToolTip('Combined ceiling for participating test phases on one platform, including separate runs.')
        self.host_workers.setToolTip('Shared ceiling across platforms and runs. Native builds and other applications need CPU headroom.')
        self.notifications = QCheckBox('Notify me when a run or transfer finishes, fails or needs an unlock')
        self.notifications.setToolTip('Shown by this computer while the Manager is open.')
        from .notifications import enabled, supported
        self.notifications.setChecked(enabled(self.path.parent))
        if supported():
            form.addRow('Notifications', self.notifications)
        layout.addLayout(form)
        self.status = QLabel()
        self.status.setWordWrap(True)
        try:
            size = load_profile(self.path).get('text_size', 0)
            if type(size) is not int or not 0 <= size <= 28:
                raise ValueError('Text size must be between 0 and 28.')
            self.size.setValue(size)
            workers = limits(self.worker_directory)
            self.platform_workers.setValue(workers['per_platform'])
            self.host_workers.setValue(workers['host'])
        except (OSError, ValueError, RuntimeError) as error:
            self.status.setText(str(error))
        folder = self.path.parent / 'configuration'
        open_folder = QPushButton('Open configuration folder')
        open_folder.setToolTip(str(folder))
        def show_folder():
            from .configuration_files import ensure_configuration
            try:
                ensure_configuration(self.path.parent)
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.resolve()))):
                    self.status.setText('Configuration folder: ' + str(folder))
            except (OSError, ValueError, RuntimeError) as error:
                self.status.setText(str(error))
        open_folder.clicked.connect(show_folder)
        layout.addStretch()
        layout.addWidget(open_folder)
        self.preview = QLabel('Build Deployment Manager · source, checks and delivery')
        self.preview.setWordWrap(True)
        self.preview.setAccessibleName('Text size preview')
        def preview_size():
            font = QFont(getattr(QApplication.instance(), '_manager_default_font', QApplication.font()))
            if self.size.value():
                font.setPointSize(self.size.value())
            self.preview.setFont(font)
        self.size.valueChanged.connect(preview_size)
        preview_size()
        layout.insertWidget(2, self.preview)
        reset = QPushButton('Use system text size')
        reset.clicked.connect(lambda: self.size.setValue(0))
        layout.insertWidget(3, reset)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        style_dialog_buttons(buttons)
        outer.addWidget(buttons)
        style_utilities(self)

    def save(self):
        try:
            from .test_workers import configure
            configure(dict(per_platform=self.platform_workers.value(), host=self.host_workers.value()), self.worker_directory)
            save_profile(self.path, {'text_size': self.size.value(),
                         **({'notifications': True} if self.notifications.isChecked() else {})},
                         allowed={'text_size', 'notifications'})
            apply_preferences(QApplication.instance(), self.path)
        except (OSError, ValueError, RuntimeError) as error:
            self.status.setText(str(error))
            return
        self.accept()
