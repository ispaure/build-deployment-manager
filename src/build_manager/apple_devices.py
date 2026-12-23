# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Structured CoreDevice commands, usable with Xcode's standard-library Python."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def _relay(text):
    if isinstance(text, str) and text:
        sys.stderr.write(text)
        sys.stderr.flush()


def device_json(arguments, *, env=None, cwd=None, timeout=60, keep_errors=False):
    """Run one devicectl command and return its successful result object.

    With keep_errors, devicectl's error text is still written to stderr, and a
    failure's CalledProcessError also carries it, so a caller can tell why it failed.
    """
    with TemporaryDirectory(prefix='build-manager-device-') as directory:
        output = Path(directory) / 'result.json'
        try:
            ran = subprocess.run(
                ['xcrun', 'devicectl', *arguments, '--timeout', str(timeout), '--json-output', str(output)],
                env=env, cwd=cwd, stdout=subprocess.DEVNULL, check=True, timeout=timeout + 10,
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
