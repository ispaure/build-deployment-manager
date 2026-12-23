# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Host tools every project's steps can rely on: the Manager's pinned Node, the Android SDK and a JDK.

An app started from the Dock or Finder gets a minimal PATH, so a project's tests found Node
only by guessing at another app's private runtime, whose folder changes on every update.
Each phase instead gets the Manager's own pinned Node (see ``firebase_tools``) first on PATH
and as ``NODE``, and ``ANDROID_HOME``/``ANDROID_SDK_ROOT`` and ``JAVA_HOME`` where they are
installed and the host or step has not set them. Nothing here downloads: ``repair`` does,
only when asked (``build-manager tooling --shared --update --confirm``).
"""
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import sys

from . import firebase_tools

NAMES = ('PATH', 'NODE', 'ANDROID_HOME', 'ANDROID_SDK_ROOT', 'JAVA_HOME')


def node():
    """The pinned Node executable, or None until it is installed."""
    path = firebase_tools.node()
    return path if path.is_file() else None


def android_sdk(environment=None):
    """The Android SDK: the host's ANDROID_HOME or ANDROID_SDK_ROOT, else its standard folder."""
    environment = os.environ if environment is None else environment
    local = Path(environment.get('LOCALAPPDATA') or Path.home())
    for value in (environment.get('ANDROID_HOME'), environment.get('ANDROID_SDK_ROOT'),
                  Path.home() / 'Library/Android/sdk', Path.home() / 'Android/Sdk', local / 'Android/Sdk'):
        if value and any((Path(value) / name).is_dir() for name in ('platform-tools', 'platforms')):
            return Path(value)
    return None


def java_home(environment=None):
    """A JDK home: the host's JAVA_HOME, else the system default, else Android Studio's bundled one."""
    environment = os.environ if environment is None else environment
    candidates = [environment.get('JAVA_HOME'), _system_java_home(),
                  '/Applications/Android Studio.app/Contents/jbr/Contents/Home']
    for value in candidates:
        if value and (Path(value) / 'bin' / ('java.exe' if os.name == 'nt' else 'java')).is_file():
            return Path(value)
    return None


@lru_cache(maxsize=1)
def _system_java_home():
    if sys.platform != 'darwin' or not Path('/usr/libexec/java_home').is_file():
        return None
    try:
        found = subprocess.run(['/usr/libexec/java_home'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout.strip() if found.returncode == 0 else None


def environment(base):
    """Variables to add to a phase's environment ``base``; the host's own settings win, except PATH."""
    added = {}
    executable = node()
    if executable is not None:
        folder = str(executable.parent)
        entries = [entry for entry in base.get('PATH', '').split(os.pathsep) if entry and entry != folder]
        added.update(PATH=os.pathsep.join([folder, *entries]), NODE=str(executable))
    sdk = android_sdk(base)
    if sdk is not None:
        added.setdefault('ANDROID_HOME', base.get('ANDROID_HOME') or str(sdk))
        added.setdefault('ANDROID_SDK_ROOT', base.get('ANDROID_SDK_ROOT') or str(sdk))
    jdk = java_home(base)
    if jdk is not None:
        added['JAVA_HOME'] = base.get('JAVA_HOME') or str(jdk)
    return added


def status():
    """What each host tool resolves to, and whether the pinned Node needs a repair."""
    executable = node()
    sdk, jdk = android_sdk(), java_home()
    rows = dict(
        node=dict(ready=executable is not None, version=firebase_tools.NODE_VERSION,
                  path=str(executable or firebase_tools.node()), repair=executable is None),
        android_sdk=dict(ready=sdk is not None, path=str(sdk) if sdk else '',
                         message='' if sdk else 'Install the Android SDK with Android Studio, or set ANDROID_HOME.'),
        java_home=dict(ready=jdk is not None, path=str(jdk) if jdk else '',
                       message='' if jdk else 'Install a JDK, or set JAVA_HOME.'))
    missing = [name for name, row in rows.items() if not row['ready']]
    return dict(status='ready' if not missing else 'missing', ready=not missing, tools=rows,
                message='Shared host tools are ready.' if not missing else 'Missing: ' + ', '.join(missing) + '.')


def repair(*, confirmed=False):
    """Install the pinned Node when it is missing; the SDK and JDK are only ever found, not installed."""
    if confirmed is not True:
        raise ValueError('Repairing shared tools downloads Node; confirm with --confirm.')
    if node() is None:
        firebase_tools.tools_directory().mkdir(parents=True, exist_ok=True)
        firebase_tools.install_node()
    return status()
