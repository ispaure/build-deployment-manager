# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The ``build-manager`` command on PATH: which Manager it runs, and a wrapper that runs this one.

A ``pip install -e`` into some other interpreter leaves a ``build-manager`` on PATH that runs
whatever checkout it was installed from, and breaks for good once that folder is deleted.
``status`` asks the command on PATH which Manager source it runs (``build-manager where``) and
compares it with the running one. ``install`` writes a small wrapper that runs this Manager's
own environment, and refuses to replace a file it did not write.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

MARK = '# build-manager wrapper written by Build Deployment Manager'
SOURCE = Path(__file__).resolve().parents[1]


def where():
    """What this command runs: its Manager source folder and interpreter."""
    return dict(source=str(SOURCE), python=sys.executable)


def target():
    """The command line the wrapper runs: this environment's console script, else its module."""
    script = Path(sys.executable).parent / ('build-manager.exe' if os.name == 'nt' else 'build-manager')
    return [str(script)] if script.is_file() else [sys.executable, '-m', 'build_manager.cli']


def wrapper_text():
    command = ' '.join("'" + part.replace("'", "'\\''") + "'" for part in target())
    return f'#!/bin/sh\n{MARK}\nexec {command} "$@"\n'


def status(path=None):
    """Whether ``build-manager`` on PATH runs this Manager, with the fix when it does not."""
    found = shutil.which('build-manager', path=path)
    row = dict(path=found or '', found=bool(found), source=str(SOURCE), ready=False)
    fix = 'build-manager tooling --install-cli --confirm'
    if not found:
        return dict(row, message='No build-manager on PATH; use the full path to the Manager\'s venv command, '
                                 'or install a wrapper with ' + fix + '.')
    try:
        ran = subprocess.run([found, 'where'], capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL)
        answer = json.loads(ran.stdout.strip().splitlines()[-1]) if ran.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        ran, answer = None, {}
    if not answer.get('source'):
        detail = ((ran.stderr or '').strip().splitlines() or [''])[-1][:300] if ran is not None else 'it did not answer'
        return dict(row, message=f'build-manager on PATH ({found}) does not run: {detail}. '
                                 'Remove that install (for an editable one, pip uninstall -y build-deployment-manager '
                                 'with its interpreter) and install a wrapper with ' + fix + '.')
    row.update(runs=answer['source'], python=answer.get('python', ''))
    if Path(answer['source']).resolve() != SOURCE:
        return dict(row, message=f"build-manager on PATH ({found}) runs another Manager, {answer['source']}. "
                                 'Install a wrapper for this one with ' + fix + '.')
    return dict(row, ready=True, message='build-manager on PATH runs this Manager.')


def install(directory=None, *, confirmed=False):
    """Write the wrapper into ``directory`` (default ~/.local/bin); report whether PATH finds it."""
    if confirmed is not True:
        raise ValueError('Installing the build-manager wrapper writes a file; confirm with --confirm.')
    if os.name == 'nt':
        raise ValueError('The build-manager wrapper is a POSIX shell script; on Windows run the venv command.')
    folder = Path(directory).expanduser() if directory else Path.home() / '.local/bin'
    path = folder / 'build-manager'
    if path.is_symlink() or path.exists() and MARK not in path.read_text(errors='replace'):
        raise ValueError(f'{path} exists and was not written by the Manager. Remove it first, for an '
                         'editable install with pip uninstall -y build-deployment-manager.')
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / '.build-manager.tmp'
    temporary.write_text(wrapper_text())
    temporary.chmod(0o755)
    os.replace(temporary, path)
    entries = [entry for entry in os.environ.get('PATH', '').split(os.pathsep) if entry]
    on_path = any(Path(entry).expanduser().resolve() == folder.resolve() for entry in entries)
    command = status()
    result = dict(installed=str(path), runs=target(), on_path=on_path, path_cli=command, ready=command['ready'])
    if not on_path:
        result['message'] = f'Wrapper installed, but {folder} is not on PATH. Add it to PATH in your shell profile.'
    elif not command['ready']:
        result['message'] = 'Wrapper installed, but an earlier PATH entry wins: ' + command['path'] + '. ' + command['message']
    else:
        result['message'] = 'build-manager on PATH now runs this Manager.'
    return result
