# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""check-project shows the App Store profiles a TestFlight project would sign with."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from build_manager import onboarding
from build_manager.buildkit import signing

SIGNED = dict(apple_signing=dict(bundle_id='io.example.game'))
RELEASED = dict(SIGNED, journey=dict(destinations={'testflight': dict(provider='testflight', build='Build')}))


def bridge(descriptor, operations=('Build iOS Development App',)):
    return SimpleNamespace(descriptor=descriptor, platforms=['ios'], operations_for=lambda target: list(operations),
                           settings_profile_path=lambda: Path('/private/profile.json'))


class DistributionCheckTests(unittest.TestCase):
    def test_only_projects_that_ship_to_the_app_store_are_checked(self):
        self.assertTrue(onboarding.releases_to_app_store(RELEASED))
        self.assertTrue(onboarding.releases_to_app_store(SIGNED, ['Build TestFlight IPA']))
        self.assertFalse(onboarding.releases_to_app_store(SIGNED, ['Build iOS Development App']))
        self.assertIsNone(onboarding.distribution_profiles(bridge(SIGNED)))
        self.assertIsNone(onboarding.distribution_profiles(bridge({'journey': RELEASED['journey']})))

    def test_a_missing_app_store_profile_is_reported_with_both_fixes(self):
        resolved = dict(team='TEAM000001', bundle_id='io.example.game', profile='AAAA', distribution_profile='',
                        targets=[dict(name='tv', bundle_id='io.example.game', platform='tvos', profile='CCCC',
                                      distribution_profile='DDDD')], problems=[])
        checked = []

        def check(values, *, distribution, platform):
            checked.append((distribution, platform))
            missing = [row['bundle_id'] for row in signing.bundles(values, platform) if not row['distribution_profile']]
            return dict(bundles=[], problems=[signing.missing_store_profiles(missing)] if missing else [])
        with mock.patch('build_manager.apple_signing.build_values', return_value=resolved) as build, \
                mock.patch.object(signing, 'check_profiles', side_effect=check):
            report = onboarding.distribution_profiles(bridge(RELEASED))
        self.assertEqual(build.call_args.kwargs, dict(refresh=False))
        self.assertEqual(checked, [(True, 'ios'), (True, 'tvos')])
        self.assertEqual(len(report['problems']), 1)
        for fix in ('export-options OUTPUT.plist --automatic', 'Download Manual Profiles', 'io.example.game'):
            self.assertIn(fix, report['problems'][0])

    def test_the_refusals_name_both_fixes(self):
        values = signing.values({'apple.team': 'TEAM000001', 'apple.bundle_id': 'io.example.game', 'apple.problems': []})
        for call in (lambda: signing.xcodebuild_arguments(values, distribution=True),
                     lambda: signing.export_options(values)):
            with self.subTest(call=call), self.assertRaisesRegex(signing.SigningError, '--automatic.*Download'):
                call()


if __name__ == '__main__':
    unittest.main()
