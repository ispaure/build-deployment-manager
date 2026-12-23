# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""iOS 16-and-older devices through pymobiledevice3, and device_install's choice of transport."""
import json
from pathlib import Path
import plistlib
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import device_install, legacy_ios

IPAD = '6f2b0c1d9e8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c'  # 40 hex digits, as A7 devices report
IPAD_ROW = dict(UniqueDeviceID=IPAD, DeviceName='iPad mini', ProductType='iPad4,7', ProductVersion='12.5.7')


def completed(stdout='', returncode=0, stderr=''):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class LegacyToolTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(legacy_ios, 'tool', return_value='/opt/pmd3')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_devices_ask_each_device_and_skip_one_that_does_not_answer(self):
        answers = {('usbmux', 'list', '--usb', '--simple'): completed(json.dumps([IPAD, 'RESTORING'])),
                   ('lockdown', 'info', '--udid', IPAD): completed(json.dumps(dict(IPAD_ROW, Extra=1))),
                   ('lockdown', 'info', '--udid', 'RESTORING'): completed(returncode=1, stderr='Incorrect mode')}
        with mock.patch('build_manager.legacy_ios.subprocess.run', side_effect=lambda argv, **_: answers[tuple(argv[1:])]):
            rows = legacy_ios.devices()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['UniqueDeviceID'], IPAD)
        self.assertNotIn('Extra', rows[0])

    def test_match_ignores_case_and_hyphens_and_refuses_two(self):
        self.assertIs(legacy_ios.match([IPAD_ROW], IPAD.upper()), IPAD_ROW)
        self.assertIsNone(legacy_ios.match([IPAD_ROW], 'other'))
        with self.assertRaisesRegex(ValueError, 'More than one'):
            legacy_ios.match([IPAD_ROW, IPAD_ROW], IPAD)

    def test_only_systems_before_ios_17_are_legacy(self):
        self.assertTrue(legacy_ios.is_legacy(IPAD_ROW))
        self.assertFalse(legacy_ios.is_legacy(dict(IPAD_ROW, ProductVersion='17.0')))
        self.assertFalse(legacy_ios.is_legacy(dict(IPAD_ROW, ProductVersion=None)))

    def test_installed_reads_installation_proxy_metadata(self):
        query = {'org.example': dict(CFBundleIdentifier='org.example', CFBundleShortVersionString='1.0', CFBundleVersion='3')}
        with mock.patch('build_manager.legacy_ios.subprocess.run', return_value=completed(json.dumps(query))) as run:
            self.assertEqual(legacy_ios.installed(IPAD, 'org.example'),
                             dict(bundleIdentifier='org.example', version='1.0', bundleVersion='3'))
            self.assertEqual(run.call_args.args[0], ['/opt/pmd3', 'apps', 'query', '--udid', IPAD, 'org.example'])
        with mock.patch('build_manager.legacy_ios.subprocess.run', return_value=completed('{}')):
            self.assertIsNone(legacy_ios.installed(IPAD, 'org.example'))

    def test_a_failure_reports_the_tool_s_last_line(self):
        with mock.patch('build_manager.legacy_ios.subprocess.run',
                        return_value=completed(returncode=1, stderr='trace\nApplicationVerificationFailed')):
            with self.assertRaisesRegex(RuntimeError, 'ApplicationVerificationFailed'):
                legacy_ios.install(IPAD, Path('/tmp/App.app'))


class MissingToolTests(unittest.TestCase):
    def test_the_tool_is_found_through_the_environment_or_explained(self):
        with TemporaryDirectory() as folder:
            executable = Path(folder) / 'pymobiledevice3'
            executable.write_text('#!/bin/sh\n')
            executable.chmod(0o755)
            with mock.patch.dict('os.environ', {legacy_ios.TOOL: str(executable)}):
                self.assertEqual(legacy_ios.tool(), str(executable))
        with mock.patch.dict('os.environ', {legacy_ios.TOOL: ''}), \
                mock.patch('build_manager.legacy_ios.shutil.which', return_value=None), \
                mock.patch('build_manager.legacy_ios.Path.home', return_value=Path('/nonexistent')):
            with self.assertRaisesRegex(legacy_ios.ToolMissing, 'uv tool install pymobiledevice3'):
                legacy_ios.tool()


def signed_app(folder, minimum='12.0'):
    app = Path(folder) / 'App.app'
    app.mkdir()
    (app / 'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier='org.example', CFBundleShortVersionString='1.0',
                                                         CFBundleVersion='3', MinimumOSVersion=minimum)))
    return app


class TransportTests(unittest.TestCase):
    def test_coredevice_wins_when_it_reaches_the_device(self):
        row = dict(identifier='X', hardwareProperties=dict(udid=IPAD), connectionProperties=dict(tunnelState='connected'))
        with mock.patch.object(device_install, 'ios_devices', return_value=[row]), \
                mock.patch.object(device_install, 'legacy_ready') as legacy:
            self.assertEqual(device_install.ios_transport(IPAD), ('coredevice', row))
            legacy.assert_not_called()

    def test_older_devices_fall_back_to_the_usb_transport(self):
        unavailable = dict(identifier='X', hardwareProperties=dict(udid=IPAD), connectionProperties=dict(tunnelState='unavailable'))
        for listing in ([unavailable], device_install.DeviceUnavailable('no CoreDevice')):
            with self.subTest(listing=listing), \
                    mock.patch.object(device_install, 'ios_devices',
                                      **(dict(side_effect=listing) if isinstance(listing, Exception) else dict(return_value=listing))), \
                    mock.patch.object(device_install, 'legacy_ready', return_value=IPAD_ROW):
                self.assertEqual(device_install.ios_transport(IPAD), ('legacy', IPAD_ROW))
                self.assertIs(device_install.ios_ready(IPAD), IPAD_ROW)

    def test_an_absent_device_waits_and_names_the_missing_tool(self):
        with mock.patch.object(device_install, 'ios_devices', return_value=[]), \
                mock.patch.object(device_install, 'legacy_ready', return_value=None), \
                mock.patch.object(legacy_ios, 'tool', side_effect=legacy_ios.ToolMissing('missing')):
            with self.assertRaisesRegex(device_install.DeviceUnavailable, 'pymobiledevice3'):
                device_install.ios_transport(IPAD)

    def test_legacy_install_checks_the_system_version_then_reads_the_app_back(self):
        identity = dict(bundleIdentifier='org.example', version='1.0', bundleVersion='3')
        with TemporaryDirectory() as folder:
            for minimum, works in (('12.0', True), ('13.0', False)):
                (Path(folder) / minimum).mkdir()
                app = signed_app(Path(folder) / minimum, minimum)
                with self.subTest(minimum=minimum), \
                        mock.patch.object(device_install, 'ios_transport', return_value=('legacy', IPAD_ROW)), \
                        mock.patch.object(device_install, 'ios_identity', return_value=identity), \
                        mock.patch.object(legacy_ios, 'install') as install, \
                        mock.patch.object(legacy_ios, 'installed', return_value=identity):
                    steps = device_install.ios_install(IPAD, app, 'org.example')
                    if not works:
                        with self.assertRaisesRegex(ValueError, 'needs iOS 13.0'):
                            next(steps)
                        install.assert_not_called()
                        continue
                    self.assertEqual(next(steps), dict(platform='ios', transport='legacy', **identity))
                    self.assertEqual(next(steps), dict(installed=identity))
                    install.assert_called_once_with(IPAD, app)

    def test_apps_on_older_devices_are_not_opened_from_the_mac(self):
        with mock.patch.object(device_install, 'ios_transport', return_value=('legacy', IPAD_ROW)):
            with self.assertRaisesRegex(RuntimeError, 'open it on the device'):
                device_install.ios_open(IPAD, 'org.example')


if __name__ == '__main__':
    unittest.main()
