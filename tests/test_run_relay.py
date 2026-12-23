# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A run started from a window outlives the window and the Manager."""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from build_manager import run_relay


@unittest.skipIf(os.name == 'nt', 'POSIX process sessions')
class RunRelayTests(unittest.TestCase):
    def test_relay_passes_output_and_exit_code(self):
        result = subprocess.run([sys.executable, '-m', 'build_manager.run_relay', '--', '-c',
                                 'import sys; print("event", flush=True); print("oops", file=sys.stderr); sys.exit(3)'],
                                capture_output=True, text=True, timeout=30, cwd=(Path(__file__).resolve().parents[1] / 'src'))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, 'event\n', 'oops\n'))

    def test_run_keeps_going_when_the_relay_is_killed(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'finished'
            code = (f'import time; print("started", flush=True); time.sleep(1.5); '
                    f'open({str(marker)!r}, "w").write("done"); print("after", flush=True)')
            relay = subprocess.Popen([sys.executable, '-m', 'build_manager.run_relay', '--', '-c', code],
                                     stdout=subprocess.PIPE, cwd=(Path(__file__).resolve().parents[1] / 'src'))
            self.assertEqual(relay.stdout.readline(), b'started\n')
            # What closing the Manager does to its child: a hard kill.
            relay.send_signal(signal.SIGKILL)
            relay.wait(10)
            relay.stdout.close()
            deadline = time.monotonic() + 10
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertEqual(marker.read_text(), 'done')

    def test_launch_goes_through_the_relay(self):
        self.assertTrue(callable(run_relay.main))
        self.assertEqual(run_relay.main([]), 2)


if __name__ == '__main__':
    unittest.main()
