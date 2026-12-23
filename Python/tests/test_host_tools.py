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
        executable.touch()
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
             mock.patch.object(firebase_tools, 'install_node') as install:
            self.assertEqual(host_tools.environment(dict(PATH='/usr/bin')), {})
            report = host_tools.status()
            self.assertEqual((report['ready'], report['tools']['node']['repair']), (False, True))
            install.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'confirm'):
                host_tools.repair()
            host_tools.repair(confirmed=True)
            install.assert_called_once_with()

    def test_repair_leaves_an_installed_node_alone(self):
        self.install_node()
        with mock.patch.object(firebase_tools, 'install_node') as install:
            self.assertTrue(host_tools.repair(confirmed=True)['tools']['node']['ready'])
        install.assert_not_called()


if __name__ == '__main__':
    unittest.main()
