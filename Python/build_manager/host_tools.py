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

Phases also inherit build tools from the host's PATH, such as Homebrew's ccache, cmake, ninja
and pkg-config. A package-manager upgrade can leave one installed but unable to start (a
library it links was replaced), and builds then fail with nothing but compile errors. Each
phase probes them with ``--version`` (``build_tools``) and its result names a broken one with
its fix. A broken ccache is bypassed: a Manager-owned ``ccache`` that runs its arguments
unchanged goes first on PATH, and ``CCACHE_DISABLE=1`` is set, so builds use the plain compiler.
"""
from functools import lru_cache
import hashlib
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from urllib.error import URLError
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
    label = ''
    executable = ''  # The command a step's result records, found on the step's PATH.

    @staticmethod
    def found_version(text):
        """The version in a fallback copy's ``--version`` output."""
        return text.removeprefix('v')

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
    label, executable = 'Node', 'node'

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
    label, executable = 'Rust', 'cargo'

    @staticmethod
    def found_version(text):
        # cargo 1.92.0 (abc1234 2025-10-01)
        words = text.split()
        return words[1] if len(words) > 1 and words[0] == 'cargo' else text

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
NAMES = tuple(tool.name for tool in MANAGED)
# Another run may be installing the same pin; wait for it rather than download twice.
INSTALL_WAIT_SECONDS = 1800


def validate_declared(value):
    """Check a descriptor's host_tools: distinct names of tools the Manager installs (its pins) or
    probes on the host's PATH before each step (BUILD_TOOLS)."""
    allowed = (*NAMES, *BUILD_TOOLS)
    if (not isinstance(value, list) or any(not isinstance(name, str) for name in value)
            or len(set(value)) != len(value) or not set(value) <= set(allowed)):
        raise ValueError('host_tools must list distinct tools: ' + ', '.join(NAMES) + ' (installed by the Manager) or '
                         + ', '.join(BUILD_TOOLS) + ' (checked on this Mac).')
    return value


def require_host(names, path=None):
    """Fail before a step runs when a declared host tool is missing or cannot start.

    A broken ccache is bypassed rather than fatal (see environment).
    """
    path = os.environ.get('PATH', '') if path is None else path
    tools = build_tools(path)
    for name in names:
        if name not in BUILD_TOOLS:
            continue
        row = tools.get(name)
        if row is None:
            raise RuntimeError(f'This project declares {name} in host_tools, but no {name} is on PATH. '
                               f'Install it, for example with brew install {name}.')
        if row['broken'] and name != 'ccache':
            source = 'Homebrew ' if 'Cellar' in Path(os.path.realpath(row['path'])).parts else ''
            raise RuntimeError(f'{source}{name} is broken: {row["message"]}; run `{row["repair"]}`.')


def ensure(names, report=lambda message: None):
    """Install each named tool that is missing at the Manager's current pin; return those installed.

    Nothing is downloaded when every tool is ready. A pin bump in the Manager names a new
    folder, so the next run that declares the tool installs it. Downloads are verified
    against the pinned checksums; an offline host or a failed checksum raises RuntimeError
    and nothing unverified is used. Concurrent runs wait for one another's install.
    """
    from .locking import workspace_lock, WorkspaceBusy
    tools = {tool.name: tool for tool in MANAGED}
    validate_declared(list(names))
    require_host(names)
    installed = []
    for name in names:
        if name not in tools:
            continue  # Probed above, not installed.
        tool = tools[name]
        if tool.ready():
            continue
        directory = firebase_tools.tools_directory()
        directory.mkdir(parents=True, exist_ok=True)
        try:
            with workspace_lock(directory / f'.install-{name}.lock', timeout=INSTALL_WAIT_SECONDS):
                if tool.ready():
                    continue
                report(f'Installing the pinned {name} {tool.version} into {directory}; '
                       'this run declares it in host_tools.')
                try:
                    tool.install()
                except URLError as error:
                    raise RuntimeError(
                        f'Cannot download the pinned {name} {tool.version}: {getattr(error, "reason", error)}. '
                        'The Manager uses only verified pinned copies; run again once this Mac is online.') from error
                except RuntimeError as error:
                    if 'checksum' not in str(error):
                        raise
                    raise RuntimeError(str(error) + ' The download was discarded and nothing unverified is used.') from error
                except subprocess.CalledProcessError as error:
                    raise RuntimeError(f'Installing the pinned {name} {tool.version} failed (exit '
                                       f'{error.returncode}); nothing unverified is used.') from error
                if not tool.ready():
                    raise RuntimeError(f'The pinned {name} {tool.version} installed incompletely; '
                                       'run again to reinstall it.')
                installed.append(name)
        except WorkspaceBusy as error:
            raise RuntimeError(f'Another run is still installing the pinned {name} {tool.version}.') from error
    return installed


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


BUILD_TOOLS = ('ccache', 'cmake', 'ninja', 'pkg-config', 'ffmpeg')
# A Homebrew binary whose dependency an upgrade replaced fails to load with this dyld message.
MISSING_LIBRARY = re.compile(r'Library not loaded: (\S+)')
# Steps never let a brew install update Homebrew or upgrade other formulae that host tools share.
HOMEBREW = {'HOMEBREW_NO_AUTO_UPDATE': '1', 'HOMEBREW_NO_INSTALL_UPGRADE': '1'}
PROBE_SECONDS = 5
PROBE_LIFETIME = 300
_probes = {}
SHIM = """#!/bin/sh
# Build Manager pass-through: this host's ccache cannot start, so compile without it.
# Builds configured while it was bypassed may keep this path; it stays valid.
case "$1" in
  ''|-*) echo 'build-manager: ccache is bypassed because it cannot start on this host.' >&2; exit 0 ;;
esac
exec "$@"
"""


def shim_directory():
    return firebase_tools.tools_directory() / 'shims'


def probe(executable):
    """Whether a build tool starts: ``--version`` answers within a few seconds. Cached briefly."""
    key = str(executable)
    now = time.monotonic()
    cached = _probes.get(key)
    if cached and now - cached[0] < PROBE_LIFETIME:
        return cached[1]
    try:
        found = subprocess.run([key, '--version'], capture_output=True, text=True, timeout=PROBE_SECONDS,
                               stdin=subprocess.DEVNULL)
        output = found.stderr or found.stdout
        missing = MISSING_LIBRARY.search(output or '')
        problem = '' if found.returncode == 0 else (
            f'missing {Path(missing.group(1)).name}' if missing else
            next((line.strip() for line in output.splitlines() if line.strip()), '')
            or f'--version exited with status {found.returncode}')
    except subprocess.TimeoutExpired:
        problem = f'--version did not answer within {PROBE_SECONDS} s'
    except OSError as error:
        problem = str(error)
    result = dict(broken=bool(problem), message=problem[:300])
    _probes[key] = (now, result)
    return result


def repair_hint(name, executable):
    """``brew reinstall <formula>`` for a Homebrew copy, else a reinstall of that path."""
    parts = Path(os.path.realpath(executable)).parts
    if 'Cellar' in parts and parts.index('Cellar') + 1 < len(parts):
        formula = parts[parts.index('Cellar') + 1]
        # An upgraded dependency is fixed by the formula's newer bottle; reinstall repairs a current one.
        return f'brew upgrade {formula}, or brew reinstall {formula} if it is already current'
    return f'Reinstall {name} ({executable})'


def build_tools(path):
    """Each build tool on ``path`` (the Manager's shim excepted) with whether it starts."""
    shims = str(shim_directory())
    entries = os.pathsep.join(entry for entry in path.split(os.pathsep) if entry and entry != shims)
    rows = {}
    for name in BUILD_TOOLS:
        found = shutil.which(name, path=entries)
        if found:
            row = dict(path=found, **probe(found))
            if row['broken']:
                row['repair'] = repair_hint(name, found)
            rows[name] = row
    return rows


def ccache_shim():
    """The pass-through ``ccache`` folder, written once; it is never removed."""
    folder = shim_directory()
    executable = folder / 'ccache'
    if not executable.is_file() or executable.read_text() != SHIM:
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / '.ccache.tmp'
        temporary.write_text(SHIM)
        temporary.chmod(0o755)
        os.replace(temporary, executable)
    return folder


def environment(base):
    """Variables to add to a phase's environment ``base``.

    The Manager's pinned tools come first on PATH and set their own variables; the host's SDK
    and JDK settings win over the standard folders.
    """
    added = dict(HOMEBREW)
    entries = [entry for entry in base.get('PATH', '').split(os.pathsep) if entry]
    folders = []
    for tool in MANAGED:
        if tool.ready():
            folders.append(str(tool.path()))
            added.update(tool.variables())
    if os.name != 'nt' and build_tools(os.pathsep.join(entries)).get('ccache', {}).get('broken'):
        # A ccache that cannot start fails every compile; CCACHE_DISABLE cannot help a binary
        # that never loads, so a pass-through ccache goes first and builds use the plain compiler.
        try:
            folders.insert(0, str(ccache_shim()))
            added['CCACHE_DISABLE'] = '1'
        except OSError:
            pass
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
    """For a step's result: which copy of each managed tool it runs (the Manager's pin or a
    fallback, keyed by tool name), and any build tool on its PATH that cannot start, with its
    fix and whether ccache was bypassed."""
    path = environment.get('PATH', '')
    result = {}
    for tool in MANAGED:
        found = shutil.which(tool.executable, path=path)
        if not found:
            continue
        pinned = tool.ready() and Path(found).parent == tool.path()
        result[tool.name] = dict(path=found, managed=pinned,
                                 version=tool.version if pinned else tool.found_version(_version(found)))
    broken = {name: row for name, row in build_tools(path).items() if row['broken']}
    if broken:
        if 'ccache' in broken:
            shim = shutil.which('ccache', path=path)
            broken['ccache']['bypassed'] = bool(shim) and Path(shim).parent == shim_directory()
        result['broken'] = broken
    return result


def broken_warning(tools):
    """One warning naming each broken build tool and its fix, or ''."""
    rows = (tools or {}).get('broken') or {}
    return ' '.join(
        f"{name} cannot start ({row.get('message') or 'unknown error'})"
        + ('; this step bypassed it (a build folder configured earlier may still call it by path:'
           ' reconfigure it)' if row.get('bypassed') else '')
        + f". Fix: {row.get('repair') or 'reinstall ' + name}." for name, row in sorted(rows.items()))


@lru_cache(maxsize=16)
def _version(executable):
    try:
        found = subprocess.run([executable, '--version'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ''
    return found.stdout.strip()[:60] if found.returncode == 0 else ''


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
    inherited = build_tools(os.environ.get('PATH', ''))
    broken = sorted(name for name, row in inherited.items() if row['broken'])
    message = 'Shared host tools are ready.' if not missing else 'Missing: ' + ', '.join(missing) + '.'
    if broken:
        message = ('' if not missing else message + ' ') + 'Broken: ' + '; '.join(
            f"{name} ({inherited[name]['message']}); fix: {inherited[name]['repair']}" for name in broken) + '.'
        if 'ccache' in broken:
            message += ' Runs bypass ccache until it is fixed.'
    # Runs never use the command on PATH (steps get BUILD_MANAGER_CLI), so it does not change readiness.
    from .cli_install import status as path_cli
    command = path_cli()
    # An absent command is a choice (callers use the venv path); only a broken or foreign one is flagged.
    if command['found'] and not command['ready']:
        message += ' ' + command['message']
    return dict(status='missing' if missing else 'broken' if broken else 'ready', ready=not missing and not broken,
                tools=rows, build_tools=inherited, path_cli=command, message=message)


def repair(*, confirmed=False):
    """Install each pinned tool that is missing; the SDK and JDK are only ever found, not installed."""
    if confirmed is not True:
        raise ValueError('Repairing shared tools downloads the pinned Node and Rust; confirm with --confirm.')
    firebase_tools.tools_directory().mkdir(parents=True, exist_ok=True)
    for tool in MANAGED:
        if not tool.ready():
            tool.install()
    return status()
