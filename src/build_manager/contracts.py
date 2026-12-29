# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Run every generic contract module in its own interpreter, without importing Qt here.

Usage::

    python -m build_manager.contracts                   # every module, one at a time
    python -m build_manager.contracts --jobs 6          # up to six child interpreters at once
    python -m build_manager.contracts test_cli test_ui  # only the named modules
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


def _child_environment(tests):
    """Return the child environment: the checkout's ``src/`` and ``vendor/`` first, plus Windows offscreen fonts."""
    environment = dict(os.environ)
    # Tests never shut down this host's simulators; the reaper's tests call it with fakes.
    environment['BUILD_MANAGER_REAPER'] = 'off'
    # Fixture installs and runs never appear in this host's Transfers and run lists.
    environment['BUILD_MANAGER_ACTIVITY'] = 'off'
    environment['BUILD_MANAGER_LATEST_BUILDS'] = 'off'
    # A suite run inside a slot: its fixtures queue for their own slots, not the suite's.
    for name in ('BUILD_MANAGER_SLOT_CLASS', 'BUILD_MANAGER_SLOT_HELD'):
        environment.pop(name, None)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(tests.parent / 'src'), str(tests.parent / 'vendor'),
                                                              os.environ.get('PYTHONPATH', ''))))
    # Windows offscreen Qt uses FreeType rather than the native font database.
    # Without a font directory, missing-glyph metrics invalidate layout checks.
    # GUI fixtures default to offscreen; an explicit platform/font choice wins.
    if (os.name == 'nt'
            and environment.get('QT_QPA_PLATFORM', 'offscreen').split(':', 1)[0] == 'offscreen'
            and 'QT_QPA_FONTDIR' not in environment):
        windows_environment = {key.upper(): value for key, value in environment.items()}
        system_root = windows_environment.get('SYSTEMROOT') or windows_environment.get('WINDIR')
        if system_root:
            fonts = Path(system_root) / 'Fonts'
            if fonts.is_dir():
                environment['QT_QPA_FONTDIR'] = str(fonts)
    return environment


def _selected(modules, names):
    """Keep the modules named in ``names`` (with or without ``.py``); reject unknown names."""
    if not names:
        return modules
    wanted = {name if name.endswith('.py') else name + '.py' for name in names}
    unknown = wanted - {module.name for module in modules}
    if unknown:
        raise ValueError('Unknown manager contract modules: ' + ', '.join(sorted(unknown)))
    return [module for module in modules if module.name in wanted]


def run_modules(tests, *, runner=subprocess.run, python=sys.executable, jobs=1, names=()):
    """A Qt fixture cannot outlive its module into a later executor thread pool.

    Keep the parent headless and propagate every abnormal child exit. The outer
    manager phase owns the aggregate deadline and all child processes; modules
    are never retried, omitted or accepted from partial success text.

    With ``jobs`` above one, children run concurrently and each module's output
    is captured and printed as one block when it finishes, so logs never
    interleave. Failures are always returned in module-name order.
    """
    if jobs < 1:
        raise ValueError('Contract jobs must be at least one.')
    tests = Path(tests).resolve()
    modules = _selected(sorted(tests.glob('test*.py')), names)
    if not modules:
        raise ValueError('No manager contract modules discovered.')
    with TemporaryDirectory(prefix='build-manager-contract-resources-') as resources:
        environment = _child_environment(tests)
        if not environment.get('BUILD_MANAGER_RESOURCES'):
            # Fixtures queue in a line of their own: they never hold this host's slots, and
            # their timing never depends on how busy the host is (no class is load-gated there),
            # and fixture captures never trip this host's free-space floor.
            from .scheduler import configure
            configure(directory=resources, admission={'heavy': [], 'min_free_gb': 0})
            environment['BUILD_MANAGER_RESOURCES'] = resources
        if not environment.get('BUILD_MANAGER_APPLE_SIGNING'):
            # Fixtures never inherit this host's general Apple signing team.
            environment['BUILD_MANAGER_APPLE_SIGNING'] = str(Path(resources) / 'apple-signing.json')
        return _run(modules, tests, environment, runner, python, jobs)


def _run(modules, tests, environment, runner, python, jobs):

    def command(module):
        return [python, '-m', 'unittest', 'discover', '-s', str(tests), '-p', module.name, '-v']

    def run_captured(module):
        result = runner(command(module), env=environment, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, errors='replace')
        print('Manager contract module: ' + module.name + '\n' + (result.stdout or ''), end='', flush=True)
        return module.name, result.returncode

    def run_streamed(module):
        print('Manager contract module: ' + module.name, flush=True)
        return module.name, runner(command(module), env=environment).returncode

    if jobs == 1:
        outcomes = map(run_streamed, modules)
    else:
        with ThreadPoolExecutor(max_workers=min(jobs, len(modules))) as pool:
            outcomes = list(pool.map(run_captured, modules))
    failed = []
    for name, returncode in outcomes:
        if returncode:
            failed.append((name, returncode))
            print(f'Manager module failed: {name} (exit {returncode})', flush=True)
    return sorted(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m build_manager.contracts',
                                     description='Run Manager contract modules, each in its own interpreter.')
    parser.add_argument('modules', nargs='*', help='Module names to run (default: every test*.py).')
    parser.add_argument('-j', '--jobs', type=int, default=1,
                        help='Child interpreters to run at once (default: 1). Output is grouped per module.')
    arguments = parser.parse_args(argv)
    tests = Path(__file__).resolve().parents[2] / 'tests'
    if not tests.is_dir():
        raise SystemExit('Manager contracts require its Git checkout installation.')
    started = time.monotonic()
    try:
        failed = run_modules(tests, jobs=arguments.jobs, names=arguments.modules)
    except ValueError as error:
        parser.error(str(error))
    print(f'Manager contracts finished in {time.monotonic() - started:.1f}s; '
          f'{len(failed)} failed module(s)' + (': ' + ', '.join(name for name, _ in failed) if failed else '.'),
          flush=True)
    return int(bool(failed))


if __name__ == '__main__':
    sys.exit(main())
