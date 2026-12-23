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
            self.assertEqual(host_tools.environment(dict(PATH='/usr/bin')), {})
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


if __name__ == '__main__':
    unittest.main()
