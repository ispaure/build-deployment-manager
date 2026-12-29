# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Optional Mac notifications for finished runs and transfers, while a Manager window is open.

Off unless **Manager settings › General** turns them on.
"""
from pathlib import Path
import shutil
import subprocess
import sys

from PySide6.QtCore import QObject, QTimer

from .latest_install import OPERATION, SEND

SCRIPT = ('on run argv', 'display notification (item 2 of argv) with title (item 1 of argv)', 'end run')
OUTCOMES = {'passed': 'Finished', 'failed': 'Failed', 'awaiting_review': 'Needs your approval',
            'unknown': 'Stopped with an unknown outcome'}


def supported():
    return sys.platform == 'darwin' or shutil.which('notify-send') is not None


def enabled(directory):
    from .profiles import load_profile
    try:
        return load_profile(Path(directory) / 'appearance.json').get('notifications') is True
    except (OSError, ValueError):
        return False


def deliver(title, text):
    # The words travel as arguments, never as script source.
    command = (['/usr/bin/osascript', *(part for line in SCRIPT for part in ('-e', line)), title, text]
               if sys.platform == 'darwin' else ['notify-send', title, text])
    try:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def transfer_notices(before, rows):
    """[(title, text)] for the transfers that changed. ``before`` is {id: state} from the last look."""
    found = []
    for row in rows:
        state, was = row.get('state'), before.get(row['id'])
        if was is None or state == was:
            continue
        name, device = row.get('project') or row.get('app') or 'App', row.get('device_name') or 'the device'
        if state == 'waiting':
            found.append((name + ' is waiting', row.get('detail') or 'Unlock ' + device + '.'))
        elif row.get('request') and state == 'installed':  # a run's own installs are part of the run's notice
            found.append((name, 'Installed on ' + device + '.'))
        elif row.get('request') and state in ('failed', 'not_installed', 'interrupted'):
            found.append((name + ' was not installed', row.get('detail') or 'The transfer to ' + device + ' stopped.'))
    return found


def run_notice(record):
    """(title, text) for a run that just ended, or None for one that says nothing new."""
    from .history import saved_row
    if record.get('operation') in (OPERATION, SEND) or not record.get('output'):
        return None  # its transfer says it; or it was only being prepared
    row = saved_row(Path(record['output']) / 'result.json')
    outcome = OUTCOMES.get((row or {}).get('status'))
    return (record.get('project') or 'Run', outcome + ': ' + (record.get('operation') or 'run') + '.') if outcome else None


class Notifier(QObject):
    def __init__(self, directory, parent=None, *, send=deliver):
        super().__init__(parent)
        self.directory, self.send = directory, send
        self.transfers, self.runs = None, {}
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.look)
        self.timer.start()

    def look(self):
        if not enabled(self.directory):
            self.transfers = None  # turning it on never reports the past
            return
        from .activity import live_runs, transfers
        rows, runs = transfers(), {row['id']: row for row in live_runs()}
        if self.transfers is not None:
            notices = transfer_notices(self.transfers, rows)
            notices += filter(None, (run_notice(record) for key, record in self.runs.items() if key not in runs))
            for title, text in notices:
                self.send(title, text)
        # One first seen counts as just begun, so a quick failure is still reported.
        self.transfers, self.runs = {row['id']: row.get('state') for row in rows}, runs
