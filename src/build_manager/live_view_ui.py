# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A simulator's or emulator's screen, refreshed about once a second. View only: it never touches the device."""
from queue import Empty, Queue

from PySide6.QtCore import QRunnable, QThreadPool, QTimer, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from .ui_components import style_button


class Capture(QRunnable):
    def __init__(self, row, display, results, reader):
        super().__init__()
        self.row, self.display, self.results, self.reader = row, display, results, reader

    def run(self):
        try:
            image, displays = self.reader(self.row, display=self.display)
            self.results.put((image, displays, ''))
        except Exception as error:  # shown in the window
            self.results.put((None, [], str(error)))


class LiveView(QDialog):
    def __init__(self, row, parent=None, *, reader=None, opener=None):
        super().__init__(parent)
        from .running_devices import open_window, screenshot
        self.row, self.reader, self.opener = row, reader or screenshot, opener or open_window
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(row['name'])
        self.results, self.pixmap, self.capturing = Queue(), QPixmap(), False
        layout = QVBoxLayout(self)
        self.screen = QLabel('Reading the screen…')
        self.screen.setAccessibleName('Screen of ' + row['name'])
        self.screen.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.screen.setWordWrap(True)
        self.screen.setMinimumSize(240, 320)
        self.screen.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        layout.addWidget(self.screen, 1)
        bar = QHBoxLayout()
        self.note = QLabel('View only · updates about once a second')
        self.note.setStyleSheet('color: palette(placeholder-text);')
        bar.addWidget(self.note, 1)
        self.displays = QComboBox()
        self.displays.setAccessibleName('Screen to show')
        self.displays.hide()
        self.displays.currentIndexChanged.connect(lambda *_: self.capture())
        bar.addWidget(self.displays)
        self.open_button = style_button(QPushButton('Open in Simulator'), 'secondary')
        self.open_button.setToolTip('Show this simulator in Apple’s Simulator app, where you can use it')
        self.open_button.setVisible(row['kind'] == 'simulator')
        self.open_button.clicked.connect(self.open_window)
        bar.addWidget(self.open_button)
        layout.addLayout(bar)
        self.resize(420, 760)
        self.collector = QTimer(self)
        self.collector.setInterval(50)
        self.collector.timeout.connect(self.collect)
        self.pause = QTimer(self)
        self.pause.setSingleShot(True)
        self.pause.setInterval(700)
        self.pause.timeout.connect(self.capture)

    def showEvent(self, event):
        super().showEvent(event)
        self.collector.start()
        self.capture()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.collector.stop()
        self.pause.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.draw()

    def capture(self):
        if self.capturing or not self.isVisible():
            return
        if self.isMinimized():
            self.pause.start()
            return
        self.capturing = True
        QThreadPool.globalInstance().start(Capture(self.row, self.displays.currentData(), self.results, self.reader))

    def collect(self):
        try:
            image, displays, error = self.results.get_nowait()
        except Empty:
            return
        self.capturing = False
        if displays and not self.displays.count():
            self.displays.blockSignals(True)
            for number, label in displays:
                self.displays.addItem(label, number)
            self.displays.blockSignals(False)
            self.displays.show()
        if error:
            self.pixmap = QPixmap()
            self.screen.setText(error)
            self.pause.setInterval(3000)
        else:
            self.pixmap.loadFromData(image)
            self.pause.setInterval(700)
            self.draw()
        self.pause.start()

    def draw(self):
        if not self.pixmap.isNull():
            ratio = self.devicePixelRatioF()
            shown = self.pixmap.scaled(self.screen.size() * ratio, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
            shown.setDevicePixelRatio(ratio)
            self.screen.setPixmap(shown)

    def open_window(self):
        try:
            self.opener(self.row)
        except Exception as error:
            self.note.setText(str(error))
