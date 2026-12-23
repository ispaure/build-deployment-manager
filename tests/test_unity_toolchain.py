# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The shared Unity toolchain helper, with the release API and packages faked: nothing is downloaded."""
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager.buildkit.toolchains import unity

VERSION, CHANGESET = '6000.3.28f1', '8f082d2fe476'


def release(modules=('ios', 'android'), revision=CHANGESET):
    item = lambda name: {'url': f'https://download.example/{name}.pkg', 'downloadSize': {'value': 1},  # noqa: E731
                         'integrity': ''}
    return {'results': [{'version': VERSION, 'shortRevision': revision, 'downloads': [
        {'type': 'PKG', **item('editor'), 'modules': [{'id': name, **item(name)} for name in modules]}]}]}


@unittest.skipIf(os.name == 'nt', 'The toolchain is fetched as macOS packages.')
class UnityToolchainTests(unittest.TestCase):
    def setUp(self):
        self.shared = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {'BUILD_MANAGER_SHARED_TOOLS': str(self.shared)}))
        self.enterContext(mock.patch.object(unity.sys, 'platform', 'darwin'))
        self.fetched, self.expanded = [], []

        def download(package, folder, log=print):
            self.fetched.append(package['name'])
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / (package['name'] + '.pkg')
            path.write_text(package['name'])
            return path

        def run(argv, check):
            self.assertEqual(argv[:2], ['pkgutil', '--expand-full'])
            name, target = Path(argv[2]).read_text(), Path(argv[3])
            self.expanded.append(name)
            payload = target / 'Payload'
            if name == 'editor':
                (payload / 'Unity' / 'Unity.app' / 'Contents').mkdir(parents=True)
            else:
                (payload / 'PlaybackEngines' / unity.MODULE_FOLDERS[name]).mkdir(parents=True)
        self.enterContext(mock.patch.object(unity, 'download', download))
        self.enterContext(mock.patch.object(unity.subprocess, 'run', run))

    def opener(self, data):
        @contextmanager
        def opened(url, timeout):
            self.assertIn('version=6000.3.28f1', url)
            yield io.StringIO(json.dumps(data))
        return opened

    def test_a_version_is_fetched_once_and_a_later_module_is_added_beside_it(self):
        path = unity.ensure(VERSION, CHANGESET, ('ios',), log=lambda text: None, opener=self.opener(release()))
        self.assertEqual(path, self.shared / 'unity' / f'{VERSION}-{CHANGESET}')
        self.assertTrue((path / 'PlaybackEngines' / 'iOSSupport').is_dir())
        self.assertEqual(self.fetched, ['editor', 'ios'])
        self.assertFalse((path / 'downloads').exists())
        self.assertTrue(unity.ready(VERSION, CHANGESET, ('ios',)))
        # Ready: no request, no download.
        unity.ensure(VERSION, CHANGESET, ('ios',), opener=None)
        unity.ensure(VERSION, CHANGESET, ('ios', 'android'), log=lambda text: None, opener=self.opener(release()))
        self.assertEqual(self.fetched, ['editor', 'ios', 'android'])
        self.assertEqual(unity.installed(), [dict(version=VERSION, changeset=CHANGESET, modules=['android', 'ios'],
                                                  path=str(path))])
        self.assertTrue(unity.remove(VERSION, CHANGESET))
        self.assertEqual(unity.installed(), [])

    def test_a_wrong_changeset_a_missing_module_and_bad_names_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'changeset 000000000000'):
            unity.ensure(VERSION, CHANGESET, opener=self.opener(release(revision='000000000000')))
        with self.assertRaisesRegex(ValueError, 'offers no module android'):
            unity.ensure(VERSION, CHANGESET, ('android',), opener=self.opener(release(modules=('ios',))))
        with self.assertRaisesRegex(ValueError, 'Unknown Unity module'):
            unity.ensure(VERSION, CHANGESET, ('switch',))
        with self.assertRaisesRegex(ValueError, 'looks like'):
            unity.directory('latest', CHANGESET)
        self.assertEqual(self.fetched, [])

    def test_the_command_prints_the_path_on_its_last_line(self):
        with mock.patch.object(unity.urllib.request, 'urlopen', self.opener(release())), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as out, mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(unity.main(['ensure', VERSION, CHANGESET, '--module', 'ios']), 0)
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])['path'],
                         str(self.shared / 'unity' / f'{VERSION}-{CHANGESET}'))


if __name__ == '__main__':
    unittest.main()
