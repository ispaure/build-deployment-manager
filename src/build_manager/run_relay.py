# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Run the executor independently of the window that started it.

The Manager window starts this relay instead of the executor. The relay starts
the executor in its own session, with its output going to files rather than a
pipe, passes that output on, and exits with the executor's code. If the window
or the whole Manager closes, only the relay ends: the run carries on like one
started from the command line, and Home follows it through its result report.
Cancelling still uses the run's cancel file. Headless: no Qt, no project code.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

POLL_SECONDS = 0.05


def start(arguments, folder):
    """Start the executor detached; returns (process, stdout path, stderr path)."""
    stdout, stderr = Path(folder) / 'stdout', Path(folder) / 'stderr'
    options = dict(stdin=subprocess.DEVNULL)
    if os.name == 'nt':
        options['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        # A session of its own: no signal sent to the window's processes reaches it.
        options['start_new_session'] = True
    with stdout.open('wb') as out, stderr.open('wb') as err:
        process = subprocess.Popen([sys.executable, *arguments], stdout=out, stderr=err, **options)
    return process, stdout, stderr


def relay(arguments, *, sink_out=None, sink_err=None):
    sink_out = sink_out or sys.stdout.buffer
    sink_err = sink_err or sys.stderr.buffer
    folder = tempfile.mkdtemp(prefix='build-manager-run-')
    process, stdout, stderr = start(arguments, folder)
    sources = [(stdout.open('rb'), sink_out), (stderr.open('rb'), sink_err)]
    if os.name != 'nt':
        # The open handles keep the data; nothing is left behind if the relay ends early.
        for path in (stdout, stderr):
            path.unlink()
        os.rmdir(folder)
    connected = True
    try:
        while True:
            finished = process.poll() is not None
            for source, sink in sources:
                chunk = source.read()
                if chunk and connected:
                    try:
                        sink.write(chunk)
                        sink.flush()
                    except (BrokenPipeError, OSError):
                        # The window went away; the run keeps going on its own.
                        connected = False
            if finished:
                break
            time.sleep(POLL_SECONDS)
    finally:
        for source, _ in sources:
            source.close()
        if os.name == 'nt':
            for path in (stdout, stderr):
                try:
                    path.unlink()
                except OSError:
                    pass
            try:
                os.rmdir(folder)
            except OSError:
                pass
    code = process.returncode
    return code if code >= 0 else 128 - code


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ['--']:
        arguments = arguments[1:]
    if not arguments:
        print('Usage: python -m build_manager.run_relay -- -m build_manager PLAN --output RESULT ...', file=sys.stderr)
        return 2
    return relay(arguments)


if __name__ == '__main__':
    sys.exit(main())
