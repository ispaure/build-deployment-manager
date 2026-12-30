# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Structured CoreDevice commands, usable with Xcode's standard-library Python."""
import json
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory


def _relay(text):
    if isinstance(text, str) and text:
        sys.stderr.write(text)
        sys.stderr.flush()


def _watched(command, watch, *, timeout, errors, **options):
    """subprocess.run for a long command: ``watch()`` is called every second, and stops it by raising."""
    ends = time.monotonic() + timeout
    with open(errors, 'w+', encoding='utf-8', errors='replace') as stderr:
        process = subprocess.Popen(command, stderr=stderr, **options)
        try:
            while True:
                try:
                    code = process.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= ends:
                        raise subprocess.TimeoutExpired(command, timeout) from None
                    watch()
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        stderr.seek(0)
        text = stderr.read()
    if code:
        raise subprocess.CalledProcessError(code, command, stderr=text)
    return subprocess.CompletedProcess(command, code, stderr=text)


def device_json(arguments, *, env=None, cwd=None, timeout=60, keep_errors=False, watch=None):
    """Run one devicectl command and return its successful result object.

    With keep_errors, devicectl's error text is still written to stderr, and a
    failure's CalledProcessError also carries it, so a caller can tell why it failed.
    ``watch`` is called every second while the command runs, and stops it by raising;
    its errors are kept too.
    """
    with TemporaryDirectory(prefix='build-manager-device-') as directory:
        output = Path(directory) / 'result.json'
        command = ['xcrun', 'devicectl', *arguments, '--timeout', str(timeout), '--json-output', str(output)]
        keep_errors = keep_errors or watch is not None
        try:
            if watch is not None:
                ran = _watched(command, watch, timeout=timeout + 10, errors=Path(directory) / 'stderr.txt',
                               env=env, cwd=cwd, stdout=subprocess.DEVNULL)
            else:
                ran = subprocess.run(
                    command, env=env, cwd=cwd, stdout=subprocess.DEVNULL, check=True, timeout=timeout + 10,
                    **(dict(stderr=subprocess.PIPE, text=True, errors='replace') if keep_errors else {}),
                )
        except subprocess.CalledProcessError as error:
            _relay(error.stderr if keep_errors else None)
            raise
        _relay(ran.stderr if keep_errors else None)
        try:
            data = json.loads(output.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError) as error:
            raise RuntimeError('Xcode device operation returned no readable JSON result.') from error
        info = data.get('info') if isinstance(data, dict) else None
        if not isinstance(info, dict) or info.get('outcome') != 'success':
            raise RuntimeError('Xcode device operation did not report success.')
        result = data.get('result')
        if not isinstance(result, dict):
            raise RuntimeError('Xcode device operation returned an invalid result.')
        return result
