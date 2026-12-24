"""An empty App Store Connect reference default follows the Apple team's stored key."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import apple_signing, command_settings


def declared(value=''):
    return dict(settings={'auth.testflight_reference': dict(value=value, kind='reference', label='Key')})


class TeamKeyTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.general = self.root / 'apple-signing.json'
        self.profile = self.root / 'profile.json'
        patch = mock.patch.dict('os.environ', {apple_signing.GENERAL_ENVIRONMENT: str(self.general)})
        patch.start()
        self.addCleanup(patch.stop)
        config = mock.patch('build_manager.shared_resources.config_directory', return_value=self.root)
        config.start()
        self.addCleanup(config.stop)
        for team in ('TEAM000001', 'TEAM000002'):
            key = self.root / 'credentials/app-store-connect' / team / 'testflight-auth.json'
            key.parent.mkdir(parents=True)
            key.write_text('{}')
        apple_signing.save_general(team='TEAM000001', path=self.general)

    def key(self, team):
        return str(self.root / 'credentials/app-store-connect' / team / 'testflight-auth.json')

    def test_an_empty_default_follows_the_general_team_then_the_project_team(self):
        values, sources = command_settings.effective(declared(), self.profile)
        self.assertEqual(values['auth.testflight_reference'], self.key('TEAM000001'))
        self.assertIn('TEAM000001', sources['auth.testflight_reference'])
        self.profile.write_text(json.dumps(dict(schema=1, values={'apple.team': 'TEAM000002'})))
        self.assertEqual(command_settings.effective(declared(), self.profile)[0]['auth.testflight_reference'],
                         self.key('TEAM000002'))

    def test_a_declared_default_a_saved_value_or_no_stored_key_is_kept(self):
        self.assertEqual(command_settings.effective(declared('~/own.json'), self.profile)[0],
                         {'auth.testflight_reference': '~/own.json'})
        self.profile.write_text(json.dumps(dict(schema=1, values={'auth.testflight_reference': '~/saved.json'})))
        self.assertEqual(command_settings.effective(declared(), self.profile)[0]['auth.testflight_reference'],
                         '~/saved.json')
        self.profile.write_text(json.dumps(dict(schema=1, values={'apple.team': 'TEAM000003'})))
        self.assertEqual(command_settings.effective(declared(), self.profile)[0]['auth.testflight_reference'], '')

    def test_saving_the_inherited_key_saves_no_override(self):
        command_settings.save(declared(), self.profile, {'auth.testflight_reference': self.key('TEAM000001')})
        self.assertEqual(json.loads(self.profile.read_text())['values'], {})


if __name__ == '__main__':
    unittest.main()
