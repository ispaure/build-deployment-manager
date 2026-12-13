# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""One application-wide event filter shared by the Manager's Qt refreshers.

An event filter on the application sees every event sent to every object, and
each Python filter adds a Qt-to-Python call per event: measurable during
layout-heavy work. Font, palette, theme and polish handlers register here, so
each event crosses into Python once and only registered types run any code.
"""
from PySide6.QtCore import QObject


class ApplicationEvents(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.handlers = {}
        app.installEventFilter(self)

    def connect(self, event_type, handler):
        """Call ``handler(watched, event)`` for every application event of ``event_type``."""
        self.handlers.setdefault(event_type, []).append(handler)

    def eventFilter(self, watched, event):
        handlers = self.handlers.get(event.type())
        if handlers:
            for handler in handlers:
                handler(watched, event)
        return False


def application_events(app):
    """The single dispatcher for ``app``, created on first use."""
    dispatcher = getattr(app, '_manager_application_events', None)
    if dispatcher is None:
        dispatcher = ApplicationEvents(app)
        app._manager_application_events = dispatcher
    return dispatcher
