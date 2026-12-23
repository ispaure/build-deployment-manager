# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Apps are zipped without AppleDouble sidecars, with the .app at the top level."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from build_manager.buildkit import packaging

DARWIN = sys.platform == 'darwin' and Path(packaging.DITTO).is_file()


class PackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = self.temp / 'build' / 'Fixture.app'
        (self.app / 'Assets').mkdir(parents=True)
        (self.app / 'Info.plist').write_bytes(b'<plist/>')
        (self.app / 'Assets' / 'data.bin').write_bytes(b'\0' * 4096)
        os.symlink('Assets/data.bin', self.app / 'link.bin')

    @unittest.skipUnless(DARWIN, 'ditto ships with macOS')
    def test_the_archive_drops_extended_attributes_and_keeps_the_app_folder_and_its_links(self):
        subprocess.run(['/usr/bin/xattr', '-w', 'com.example.note', 'kept out', str(self.app / 'Info.plist')],
                       check=True)
        archive = self.temp / 'out' / 'Fixture.zip'
        archive.parent.mkdir()
        archive.write_bytes(b'an older archive')
        result = packaging.zip_app(self.app, archive)
        with zipfile.ZipFile(archive) as opened:
            names = opened.namelist()
            link = opened.getinfo('Fixture.app/link.bin')
        self.assertIn('Fixture.app/Info.plist', names)
        self.assertEqual(packaging.sidecars(archive), [])
        self.assertEqual(link.external_attr >> 28, 0xA)  # Still a symbolic link.
        self.assertEqual((result['entries'], result['app'], result['bytes']),
                         (len(names), 'Fixture.app', archive.stat().st_size))
        self.assertEqual(result['sha256'], packaging.digest(archive))

    @unittest.skipUnless(DARWIN, 'ditto ships with macOS')
    def test_store_writes_entries_uncompressed_and_the_command_finds_the_one_app(self):
        archive = self.temp / 'Fixture.zip'
        found = subprocess.run([sys.executable, '-m', 'build_manager.buildkit.packaging', 'zip-app', '--find-in',
                                str(self.app.parent), str(archive), '--store'], capture_output=True, text=True)
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual(json.loads(found.stdout)['status'], 'passed')
        with zipfile.ZipFile(archive) as opened:
            entry = opened.getinfo('Fixture.app/Assets/data.bin')
            # ditto marks level-0 entries as deflated, but stores their bytes uncompressed.
            self.assertGreaterEqual(entry.compress_size, entry.file_size)

    def test_sidecars_are_refused_and_the_archive_removed(self):
        archive = self.temp / 'Fixture.zip'

        def ditto(argv, **options):
            with zipfile.ZipFile(argv[-1], 'w') as opened:
                opened.writestr('Fixture.app/Info.plist', '<plist/>')
                opened.writestr('__MACOSX/Fixture.app/._Info.plist', 'sidecar')
        if DARWIN:
            with self.assertRaisesRegex(RuntimeError, '1 AppleDouble sidecars'):
                packaging.zip_app(self.app, archive, run=ditto)
            self.assertFalse(archive.exists())

    def test_only_a_built_app_folder_is_packaged_and_folders_must_hold_exactly_one(self):
        with self.assertRaisesRegex(ValueError, 'Expected an .app folder'):
            packaging.zip_app(self.app / 'Assets', self.temp / 'x.zip')
        (self.app / 'Info.plist').unlink()
        with self.assertRaisesRegex(ValueError, 'no Info.plist'):
            packaging.zip_app(self.app, self.temp / 'x.zip')
        (self.temp / 'build' / 'Other.app').mkdir()
        with self.assertRaisesRegex(ValueError, 'found Fixture.app, Other.app'):
            packaging.single_app(self.temp / 'build')
        found = subprocess.run([sys.executable, '-m', 'build_manager.buildkit.packaging', 'zip-app', '--find-in',
                                str(self.temp / 'build'), str(self.temp / 'x.zip')], capture_output=True, text=True)
        self.assertEqual((found.returncode, json.loads(found.stdout)['status']), (1, 'failed'))


if __name__ == '__main__':
    unittest.main()
