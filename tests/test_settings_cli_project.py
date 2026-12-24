"""`settings apple --project` resets and `settings retire-keys`, through the CLI."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from build_manager import apple_signing
from build_manager.api import ManagerAPI
from build_manager.cli import main

DESCRIPTOR = dict(apple_signing=dict(bundle_id='io.example.game'))


class ProjectSettingsCommandTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.profile = self.root / 'projects/Game/profile.json'
        self.profile.parent.mkdir(parents=True)
        general = mock.patch.dict('os.environ', {apple_signing.GENERAL_ENVIRONMENT: str(self.root / 'apple.json')})
        general.start()
        self.addCleanup(general.stop)
        apple_signing.save_general(team='TEAM000001')
        self.declared = {'build.mode': {}, 'apple.team': {}}
        self.bridge = SimpleNamespace(descriptor=DESCRIPTOR, row=dict(name='Game'),
                                      settings_profile_path=lambda: self.profile,
                                      load_settings=lambda: dict(self.declared))
        project = mock.patch.object(ManagerAPI, '_project', return_value=self.bridge)
        project.start()
        self.addCleanup(project.stop)
        rows = mock.patch.object(apple_signing, 'project_rows', return_value=[])
        rows.start()
        self.addCleanup(rows.stop)

    def run_cli(self, *argv, code=0):
        stream = StringIO()
        with redirect_stdout(stream):
            self.assertEqual(main(['--registry', str(self.root / 'registry'), 'settings', *argv]), code)
        return json.loads(stream.getvalue().splitlines()[-1]) if code == 0 else None

    def saved(self):
        return json.loads(self.profile.read_text())['values']

    def test_a_project_sets_and_resets_its_own_team_and_profile(self):
        self.run_cli('apple', '--project', 'Game', '--team', 'OTHERTEAM1')
        uuid = '11111111-1111-1111-1111-111111111111'
        apple_signing.save(DESCRIPTOR, self.profile, {'apple.profile': uuid})
        self.assertEqual(self.saved(), {'apple.team': 'OTHERTEAM1', 'apple.profile': uuid})
        shown = self.run_cli('apple', '--project', 'Game', '--reset-team', '--reset-profile')
        self.assertEqual(self.saved(), {})
        self.assertEqual(shown['general']['team'], 'TEAM000001')  # the general team is unchanged
        self.assertEqual(apple_signing.general()['apple.team'], 'TEAM000001')

    def test_resets_need_a_project_and_a_project_has_no_style(self):
        for argv in (('--reset-team',), ('--project', 'Game', '--style', 'automatic'),
                     ('--project', 'Game', '--clear-team'), ('--project', 'Game', '--team', 'OTHERTEAM1', '--reset-team')):
            with self.subTest(argv=argv), redirect_stdout(StringIO()), mock.patch('sys.stderr', StringIO()):
                self.assertNotEqual(main(['--registry', str(self.root / 'registry'), 'settings', 'apple', *argv]), 0)
        self.assertEqual(apple_signing.general()['apple.team'], 'TEAM000001')

    def test_stale_keys_are_listed_then_retired_with_a_receipt(self):
        values = {'build.mode': 'fast', 'ios.team': 'OLDTEAM001', 'ios.profile': '22c4bbcd',
                  'apple.team': 'TEAM000002', 'devices.ios': ['phone']}
        self.profile.write_text(json.dumps(dict(schema=1, values=values)))
        listed = self.run_cli('retire-keys', '--project', 'Game')
        self.assertEqual((listed['stale'], listed['retired']), (['ios.profile', 'ios.team'], []))
        self.assertEqual(self.saved(), values)  # a preview changes nothing
        with redirect_stdout(StringIO()), mock.patch('sys.stderr', StringIO()):
            for key in ('build.mode', 'devices.ios', 'apple.team', 'missing.key'):
                with self.subTest(key=key):
                    self.assertNotEqual(main(['--registry', str(self.root / 'registry'), 'settings', 'retire-keys',
                                              '--project', 'Game', '--key', key, '--apply']), 0)
        one = self.run_cli('retire-keys', '--project', 'Game', '--key', 'ios.team', '--apply')
        self.assertEqual((one['retired'], one['stale']), (['ios.team'], ['ios.profile']))
        rest = self.run_cli('retire-keys', '--project', 'Game', '--apply')
        self.assertEqual(self.saved(), {'build.mode': 'fast', 'apple.team': 'TEAM000002', 'devices.ios': ['phone']})
        receipts = sorted((self.profile.parent / 'retired-settings').glob('*.json'))
        self.assertEqual(len(receipts), 2)
        self.assertEqual(json.loads(Path(rest['receipt']).read_text())['retired'], {'ios.profile': '22c4bbcd'})
        self.assertEqual(json.loads(receipts[0].read_text())['retired'], {'ios.team': 'OLDTEAM001'})


if __name__ == '__main__':
    unittest.main()
