# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Every phase finds the Manager's pinned Node, the Android SDK and a JDK the same way, without downloads."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import Phase, firebase_tools, host_tools
from build_manager.executor import phase_environment


class HostToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.tools = self.temp / 'tools'
        self.enterContext(mock.patch.dict(os.environ, {firebase_tools.DIRECTORY_ENVIRONMENT: str(self.tools)}))
        self.sdk = self.temp / 'sdk'
        (self.sdk / 'platform-tools').mkdir(parents=True)
        self.jdk = self.temp / 'jdk'
        (self.jdk / 'bin').mkdir(parents=True)
        (self.jdk / 'bin/java').touch()
        self.enterContext(mock.patch.object(host_tools, '_system_java_home', return_value=None))
        self.enterContext(mock.patch.dict(host_tools._probes, clear=True))

    def install_node(self):
        executable = firebase_tools.node()
        executable.parent.mkdir(parents=True)
        executable.touch(mode=0o755)
        return executable

    def test_phases_get_the_pinned_node_first_and_installed_sdk_and_jdk(self):
        executable = self.install_node()
        base = dict(PATH='/usr/bin' + os.pathsep + str(executable.parent), ANDROID_HOME=str(self.sdk),
                    JAVA_HOME=str(self.jdk))
        added = host_tools.environment(base)
        self.assertEqual(added['PATH'].split(os.pathsep), [str(executable.parent), '/usr/bin'])
        self.assertEqual(added['NODE'], str(executable))
        self.assertEqual((added['ANDROID_HOME'], added['ANDROID_SDK_ROOT']), (str(self.sdk), str(self.sdk)))
        self.assertEqual(added['JAVA_HOME'], str(self.jdk))
        # The host's own settings win, and a step's own environment wins over both.
        phase = Phase('check', ('node', '--version'), str(self.temp), environment={'NODE': '/elsewhere/node'})
        with mock.patch.dict(os.environ, dict(base, ANDROID_SDK_ROOT='/host/sdk')):
            child = phase_environment(phase)
        self.assertEqual(child['NODE'], '/elsewhere/node')
        self.assertEqual(child['ANDROID_SDK_ROOT'], '/host/sdk')
        self.assertTrue(child['PATH'].startswith(str(executable.parent)))

    def test_nothing_is_added_or_downloaded_for_tools_that_are_missing(self):
        with mock.patch.object(Path, 'home', return_value=self.temp / 'home'), \
             mock.patch.object(firebase_tools, 'install_node') as install, \
             mock.patch.object(host_tools.Rust, 'install') as rust:
            self.assertEqual(host_tools.environment(dict(PATH='/usr/bin')), host_tools.HOMEBREW)
            report = host_tools.status()
            self.assertEqual((report['ready'], report['tools']['node']['repair'], report['tools']['rust']['repair']),
                             (False, True, True))
            install.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'confirm'):
                host_tools.repair()
            host_tools.repair(confirmed=True)
            install.assert_called_once_with()
            rust.assert_called_once_with()

    def test_repair_leaves_an_installed_node_alone(self):
        self.install_node()
        with mock.patch.object(firebase_tools, 'install_node') as install, mock.patch.object(host_tools.Rust, 'install'):
            self.assertTrue(host_tools.repair(confirmed=True)['tools']['node']['ready'])
        install.assert_not_called()

    def test_the_pinned_rust_comes_first_once_its_install_is_complete(self):
        rust = host_tools.Rust()
        (rust.path()).mkdir(parents=True)
        (rust.path() / 'cargo').touch()
        self.assertNotIn('CARGO_HOME', host_tools.environment(dict(PATH='/usr/bin')))  # Not marked complete.
        (rust.home() / host_tools.COMPLETE).touch()
        added = host_tools.environment(dict(PATH='/usr/bin', CARGO_HOME='/elsewhere'))
        self.assertEqual(added['PATH'].split(os.pathsep), [str(rust.path()), '/usr/bin'])
        self.assertEqual((added['CARGO_HOME'], added['RUSTUP_HOME']),
                         (str(rust.home() / 'cargo'), str(rust.home() / 'rustup')))

    def test_rust_installs_only_a_rustup_init_matching_its_pin(self):
        class Response:
            def __init__(self, body):
                self.body = [body, b'']
            def read(self, size):
                return self.body.pop(0)
            def __enter__(self):
                return self
            def __exit__(self, *error):
                return False

        rust = host_tools.Rust()
        self.tools.mkdir()
        body = b'rustup-init bytes'
        digest = __import__('hashlib').sha256(body).hexdigest()
        with mock.patch.object(host_tools, 'rust_host', return_value='aarch64-apple-darwin'), \
             mock.patch.object(host_tools, 'urlopen', side_effect=lambda *a, **k: Response(body)) as fetched, \
             mock.patch.object(host_tools.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'checksum'):
                rust.install()
            run.assert_not_called()
            self.assertFalse(rust.ready())
            with mock.patch.dict(host_tools.RUSTUP_SHA256, {'aarch64-apple-darwin': digest}):
                rust.install()
        self.assertIn('/rustup/archive/1.29.3/aarch64-apple-darwin/rustup-init', fetched.call_args.args[0])
        argv, env = run.call_args.args[0], run.call_args.kwargs['env']
        self.assertEqual(argv[1:], ['-y', '--no-modify-path', '--profile', 'minimal', '--default-toolchain',
                                    host_tools.RUST_VERSION, '--target', 'aarch64-apple-ios'])
        self.assertEqual(env['RUSTUP_HOME'], str(rust.home() / 'rustup'))
        self.assertTrue((rust.home() / host_tools.COMPLETE).is_file())

    def test_a_step_records_which_node_it_ran(self):
        executable = self.install_node()
        self.assertEqual(host_tools.used(dict(PATH=str(executable.parent))),
                         dict(node=dict(path=str(executable), version=firebase_tools.NODE_VERSION, managed=True)))
        other = self.temp / 'brew/bin/node'
        other.parent.mkdir(parents=True)
        other.write_text('#!/bin/sh\necho v26.1.0\n')
        other.chmod(0o755)
        self.assertEqual(host_tools.used(dict(PATH=str(other.parent)))['node'],
                         dict(path=str(other), version='26.1.0', managed=False))
        self.assertEqual(host_tools.used(dict(PATH=str(self.temp / 'none'))), {})
        from build_manager.workflow_cards_ui import node_label
        self.assertEqual(node_label(dict(host_tools=host_tools.used(dict(PATH=str(other.parent))))),
                         ' · Node 26.1.0 (not the Manager’s)')

    def test_a_step_records_which_rust_it_ran(self):
        rust = host_tools.Rust()
        cargo = rust.path() / 'cargo'
        cargo.parent.mkdir(parents=True)
        cargo.write_text('#!/bin/sh\nexit 1\n')
        cargo.chmod(0o755)
        (rust.home() / host_tools.COMPLETE).write_text('done')
        self.assertEqual(host_tools.used(dict(PATH=str(cargo.parent)))['rust'],
                         dict(path=str(cargo), version=host_tools.RUST_VERSION, managed=True))
        other = self.temp / 'brew/bin/cargo'
        other.parent.mkdir(parents=True)
        other.write_text('#!/bin/sh\necho "cargo 1.92.0 (abc1234 2025-10-01)"\n')
        other.chmod(0o755)
        self.assertEqual(host_tools.used(dict(PATH=str(other.parent)))['rust'],
                         dict(path=str(other), version='1.92.0', managed=False))
        from build_manager.workflow_cards_ui import node_label
        both = host_tools.used(dict(PATH=str(cargo.parent) + os.pathsep + str(self.install_node().parent)))
        self.assertEqual(node_label(dict(host_tools=both)),
                         f' · Node {firebase_tools.NODE_VERSION} · Rust {host_tools.RUST_VERSION}')

    def brew_tool(self, formula, name, script):
        """A Homebrew-style install: the Cellar copy, linked from brew/bin."""
        cellar = self.temp / f'brew/Cellar/{formula}/1.0/bin/{name}'
        cellar.parent.mkdir(parents=True, exist_ok=True)
        cellar.write_text('#!/bin/sh\n' + script + '\n')
        cellar.chmod(0o755)
        link = self.temp / 'brew/bin' / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(cellar)
        return link

    @unittest.skipIf(os.name == 'nt', 'Homebrew build tools are POSIX')
    def test_a_broken_ccache_is_bypassed_named_and_given_its_fix(self):
        self.brew_tool('ccache', 'ccache', "echo 'dyld[1]: Library not loaded: libfmt.11.dylib' >&2; exit 134")
        self.brew_tool('cmake', 'cmake', 'echo cmake version 4.1.0')
        brew = str(self.temp / 'brew/bin')
        added = host_tools.environment(dict(PATH=brew + os.pathsep + '/usr/bin:/bin'))
        shims = host_tools.shim_directory()
        self.assertEqual(added['PATH'].split(os.pathsep)[0], str(shims))
        self.assertEqual(added['CCACHE_DISABLE'], '1')
        # The pass-through runs the compiler it was given and accepts ccache's own options.
        import subprocess
        shim = str(shims / 'ccache')
        self.assertEqual(subprocess.run([shim, '/bin/echo', 'compiled'], capture_output=True, text=True).stdout,
                         'compiled\n')
        self.assertEqual(subprocess.run([shim, '--version'], capture_output=True).returncode, 0)
        tools = host_tools.used(dict(PATH=added['PATH']))
        self.assertEqual(set(tools['broken']), {'ccache'})
        row = tools['broken']['ccache']
        self.assertTrue(row['bypassed'])
        self.assertIn('missing libfmt.11.dylib', row['message'])
        self.assertEqual(row['repair'], 'brew upgrade ccache, or brew reinstall ccache if it is already current')
        self.assertIn('bypassed it', host_tools.broken_warning(tools))
        with mock.patch.dict(os.environ, {'PATH': brew}):
            report = host_tools.status()
        self.assertFalse(report['build_tools']['cmake']['broken'])
        self.assertTrue(report['build_tools']['ccache']['broken'])
        self.assertIn('Broken: ccache', report['message'])
        self.assertIn('bypass ccache', report['message'])
        self.assertFalse(report['ready'])
        from build_manager.workflow_cards_ui import node_label
        self.assertEqual(node_label(dict(host_tools=tools)), '')

    @unittest.skipIf(os.name == 'nt', 'Homebrew build tools are POSIX')
    def test_working_or_slow_build_tools(self):
        self.brew_tool('ccache', 'ccache', 'echo ccache version 4.12')
        self.brew_tool('pkgconf', 'pkg-config', 'sleep 5')
        brew = str(self.temp / 'brew/bin')
        with mock.patch.object(host_tools, 'PROBE_SECONDS', 0.5):
            added = host_tools.environment(dict(PATH=brew))
            tools = host_tools.used(dict(PATH=brew))
        self.assertNotIn('CCACHE_DISABLE', added)
        self.assertNotIn(str(host_tools.shim_directory()), added.get('PATH', ''))
        self.assertEqual(set(tools['broken']), {'pkg-config'})
        self.assertIn('did not answer', tools['broken']['pkg-config']['message'])
        self.assertTrue(tools['broken']['pkg-config']['repair'].startswith('brew upgrade pkgconf'))
        self.assertNotIn('bypassed', host_tools.broken_warning(tools))


if __name__ == '__main__':
    unittest.main()
