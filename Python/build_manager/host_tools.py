# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Host tools every project's steps can rely on: the Manager's pinned Node and Rust, the Android SDK and a JDK.

An app started from the Dock or Finder gets a minimal PATH, so a project's steps found Node or
Rust only by guessing at another app's private runtime or a scratch folder, which a cleanup or
an update could take away. Each phase instead gets the Manager's own pinned copies, kept in the
shared tools folder (see ``firebase_tools.tools_directory``), first on PATH: Node as ``NODE``,
Rust as ``CARGO_HOME`` and ``RUSTUP_HOME``. A Homebrew or other copy on PATH is only a
fallback, so an upgrade elsewhere never changes what a gate runs. ``ANDROID_HOME``,
``ANDROID_SDK_ROOT`` and ``JAVA_HOME`` name an installed SDK and JDK where the host has not set
them. Nothing here downloads during a run: ``repair`` does, only when asked
(``build-manager tooling --shared --update --confirm``).
"""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from . import firebase_tools

RUSTUP_VERSION = '1.29.3'
# From https://static.rust-lang.org/rustup/archive/1.29.3/<target>/rustup-init.sha256
RUSTUP_SHA256 = {
    'aarch64-apple-darwin': '63752a1919a3a4793173ec70f8f212621a7ce38ba6a246095984482f4de20f9f',
    'x86_64-apple-darwin': 'bc107f1fb0228de7fa32413c89c1b305cea9cd256e94b01150cd054128145429',
}
RUST_VERSION = '1.100.1'
# Cross-compilation targets added to the host's own; rustup checks each against its signed manifest.
RUST_TARGETS = ('aarch64-apple-ios',)
COMPLETE = '.complete'


class ManagedTool:
    """A tool the Manager pins, installs into the shared tools folder and puts first on PATH."""
    name = version = ''

    def ready(self):
        raise NotImplementedError

    def path(self):
        """The folder that goes first on PATH."""
        raise NotImplementedError

    def variables(self):
        return {}

    def install(self):
        raise NotImplementedError

    def describe(self):
        return dict(ready=self.ready(), version=self.version, path=str(self.path()), repair=not self.ready())


class Node(ManagedTool):
    name, version = 'node', firebase_tools.NODE_VERSION

    def ready(self):
        return firebase_tools.node().is_file()

    def path(self):
        return firebase_tools.node().parent

    def variables(self):
        return dict(NODE=str(firebase_tools.node()))

    def install(self):
        firebase_tools.install_node()


def rust_host():
    machine = {'arm64': 'aarch64', 'aarch64': 'aarch64', 'x86_64': 'x86_64'}.get(os.uname().machine.lower())
    if sys.platform != 'darwin' or machine is None:
        raise RuntimeError(f'No pinned rustup-init for {sys.platform} {os.uname().machine}.')
    return f'{machine}-apple-darwin'


class Rust(ManagedTool):
    name, version = 'rust', RUST_VERSION

    def home(self):
        return firebase_tools.tools_directory() / f'rust-{RUST_VERSION}'

    def ready(self):
        return (self.home() / COMPLETE).is_file() and (self.path() / 'cargo').is_file()

    def path(self):
        return self.home() / 'cargo/bin'

    def variables(self):
        return dict(CARGO_HOME=str(self.home() / 'cargo'), RUSTUP_HOME=str(self.home() / 'rustup'))

    def describe(self):
        return dict(super().describe(), targets=list(RUST_TARGETS), rustup=RUSTUP_VERSION)

    def install(self):
        host = rust_host()
        home = self.home()
        # rustup writes absolute paths into its home, so install in place and mark it complete last.
        shutil.rmtree(home, ignore_errors=True)
        home.mkdir(parents=True)
        with TemporaryDirectory(dir=firebase_tools.tools_directory()) as directory:
            installer = Path(directory) / 'rustup-init'
            digest = hashlib.sha256()
            url = f'https://static.rust-lang.org/rustup/archive/{RUSTUP_VERSION}/{host}/rustup-init'
            with urlopen(url, timeout=120) as response, installer.open('wb') as output:
                for chunk in iter(lambda: response.read(1 << 20), b''):
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != RUSTUP_SHA256[host]:
                raise RuntimeError(f'rustup-init {RUSTUP_VERSION} download failed its pinned checksum.')
            installer.chmod(0o755)
            targets = [argument for target in RUST_TARGETS for argument in ('--target', target)]
            subprocess.run([str(installer), '-y', '--no-modify-path', '--profile', 'minimal',
                            '--default-toolchain', RUST_VERSION, *targets], check=True,
                           env=dict(os.environ, **self.variables()))
        (home / COMPLETE).write_text(f'rustup {RUSTUP_VERSION}, Rust {RUST_VERSION}, {" ".join(RUST_TARGETS)}\n')


MANAGED = (Node(), Rust())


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
    """Variables to add to a phase's environment ``base``.

    The Manager's pinned tools come first on PATH and set their own variables; the host's SDK
    and JDK settings win over the standard folders.
    """
    added = {}
    entries = [entry for entry in base.get('PATH', '').split(os.pathsep) if entry]
    folders = []
    for tool in MANAGED:
        if tool.ready():
            folders.append(str(tool.path()))
            added.update(tool.variables())
    if folders:
        added['PATH'] = os.pathsep.join([*folders, *(entry for entry in entries if entry not in folders)])
    sdk = android_sdk(base)
    if sdk is not None:
        added['ANDROID_HOME'] = base.get('ANDROID_HOME') or str(sdk)
        added['ANDROID_SDK_ROOT'] = base.get('ANDROID_SDK_ROOT') or str(sdk)
    jdk = java_home(base)
    if jdk is not None:
        added['JAVA_HOME'] = base.get('JAVA_HOME') or str(jdk)
    return added


def used(environment):
    """Which Node a step with this environment runs, for its result: the Manager's pin or a fallback."""
    found = shutil.which('node', path=environment.get('PATH', ''))
    if not found:
        return {}
    pinned = Path(found) == firebase_tools.node()
    return dict(node=dict(path=found, version=firebase_tools.NODE_VERSION if pinned else _version(found),
                          managed=pinned))


@lru_cache(maxsize=16)
def _version(executable):
    try:
        found = subprocess.run([executable, '--version'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ''
    return found.stdout.strip().removeprefix('v')[:40] if found.returncode == 0 else ''


def status():
    """What each host tool resolves to, and whether a pinned tool needs a repair."""
    sdk, jdk = android_sdk(), java_home()
    rows = {tool.name: tool.describe() for tool in MANAGED}
    rows.update(
        android_sdk=dict(ready=sdk is not None, path=str(sdk) if sdk else '',
                         message='' if sdk else 'Install the Android SDK with Android Studio, or set ANDROID_HOME.'),
        java_home=dict(ready=jdk is not None, path=str(jdk) if jdk else '',
                       message='' if jdk else 'Install a JDK, or set JAVA_HOME.'))
    missing = [name for name, row in rows.items() if not row['ready']]
    return dict(status='ready' if not missing else 'missing', ready=not missing, tools=rows,
                message='Shared host tools are ready.' if not missing else 'Missing: ' + ', '.join(missing) + '.')


def repair(*, confirmed=False):
    """Install each pinned tool that is missing; the SDK and JDK are only ever found, not installed."""
    if confirmed is not True:
        raise ValueError('Repairing shared tools downloads the pinned Node and Rust; confirm with --confirm.')
    firebase_tools.tools_directory().mkdir(parents=True, exist_ok=True)
    for tool in MANAGED:
        if not tool.ready():
            tool.install()
    return status()
