# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A working-tree plan whose submodule is checked out away from its gitlink is named, not built silently."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from build_manager.bridge import moved_submodules
from build_manager.review_presentation import moved_submodules_warning


def git(folder, *args):
    environment = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                       GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')
    return subprocess.run(['git', '-C', str(folder), '-c', 'protocol.file.allow=always', *args], check=True,
                          capture_output=True, text=True, env=environment).stdout.strip()


class MovedSubmoduleTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        library = self.temp / 'library'
        library.mkdir()
        git(library, 'init', '-q')
        (library / 'a.txt').write_text('one')
        git(library, 'add', '.'); git(library, 'commit', '-qm', 'one')
        self.first = git(library, 'rev-parse', 'HEAD')
        self.root = self.temp / 'project'
        self.root.mkdir()
        git(self.root, 'init', '-q')
        git(self.root, 'submodule', 'add', '-q', str(library), 'vendor/library')
        git(self.root, 'commit', '-qm', 'pin')
        (library / 'a.txt').write_text('two')
        git(library, 'commit', '-qam', 'two')
        self.second = git(library, 'rev-parse', 'HEAD')

    def source(self, selection='working-tree'):
        return dict(selection=selection, gitlinks={'vendor/library': self.first, 'vendor/absent': self.first})

    def test_a_checked_out_submodule_away_from_its_gitlink_is_reported(self):
        self.assertEqual(moved_submodules(self.root, self.source()), {})
        git(self.root / 'vendor/library', 'fetch', '-q', 'origin')
        git(self.root / 'vendor/library', 'checkout', '-q', self.second)
        moved = moved_submodules(self.root, self.source())
        self.assertEqual(moved, {'vendor/library': dict(recorded=self.first, checked_out=self.second)})
        # A committed revision is meant to build the gitlink.
        self.assertEqual(moved_submodules(self.root, self.source('HEAD')), {})
        self.assertEqual(moved_submodules(self.root, dict(selection='working-tree')), {})
        warning = moved_submodules_warning(moved)
        self.assertIn('vendor/library at ' + self.first[:7] + ', not the checked-out ' + self.second[:7], warning)
        self.assertIn('Commit the submodule move', warning)


if __name__ == '__main__':
    unittest.main()
