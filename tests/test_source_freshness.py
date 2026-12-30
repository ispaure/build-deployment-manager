import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from build_manager.source_freshness import (declared_source, freshness, freshness_text, freshness_tooltip,
                                            pathspecs)


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


class FreshnessTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        git(self.root, 'init', '-q')
        git(self.root, 'config', 'user.email', 'test@example.invalid')
        git(self.root, 'config', 'user.name', 'Test')
        (self.root / 'src').mkdir()
        (self.root / 'docs').mkdir()
        (self.root / 'build-project.json').write_text(json.dumps(
            dict(commands=dict(source=['src'], excluded=['src/*.md'], operations={}))))
        self.commit('src/app.c', 'one')

    def tearDown(self):
        self.temp.cleanup()

    def commit(self, name, text):
        (self.root / name).write_text(text)
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-q', '-m', f'change {name}')
        return git(self.root, 'rev-parse', 'HEAD')

    def rows(self, commit, status='passed', dirty=False):
        return [dict(status='failed', commit='0' * 40), dict(status=status, commit=commit, dirty=dirty,
                                                             operation='build-and-deliver')]

    def test_current_when_newest_completed_run_built_head(self):
        head = git(self.root, 'rev-parse', 'HEAD')
        facts = freshness(self.root, self.rows(head), declared_source(self.root))
        self.assertEqual(facts['state'], 'current')
        self.assertEqual(freshness_text(facts), 'Built')

    def test_counts_only_commits_in_the_declared_source(self):
        built = git(self.root, 'rev-parse', 'HEAD')
        self.commit('docs/guide.md', 'docs only')
        self.commit('src/notes.md', 'excluded pattern')
        declared = declared_source(self.root)
        self.assertEqual(freshness(self.root, self.rows(built), declared)['state'], 'current')
        self.commit('src/app.c', 'two')
        self.commit('src/app.c', 'three')
        facts = freshness(self.root, self.rows(built), declared)
        self.assertEqual((facts['state'], facts['behind']), ('behind', 2))
        self.assertEqual(freshness_text(facts), '2 commits not built')
        self.assertIn('Not built yet:', freshness_tooltip(facts))
        # Without a declaration every commit counts.
        self.assertEqual(freshness(self.root, self.rows(built))['behind'], 4)

    def test_uncommitted_changes_and_never_built(self):
        head = git(self.root, 'rev-parse', 'HEAD')
        (self.root / 'src/app.c').write_text('edited')
        self.assertEqual(freshness(self.root, self.rows(head))['state'], 'uncommitted')
        self.assertEqual(freshness(self.root, self.rows(head, status='failed'))['state'], 'never')
        self.assertEqual(freshness_text(dict(state='never')), 'Never built')

    def test_a_commit_the_checkout_lacks_is_behind_without_a_count(self):
        facts = freshness(self.root, self.rows('1' * 40))
        self.assertEqual((facts['state'], facts['behind']), ('behind', None))
        self.assertEqual(freshness_text(facts), 'Newer commits not built')

    def test_not_a_git_checkout(self):
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(freshness(other, [])['state'], 'unknown')

    def test_source_inside_a_submodule_counts_its_pin(self):
        # A gitlink entry, as a submodule leaves in the index, without cloning one.
        git(self.root, 'update-index', '--add', '--cacheinfo', f"160000,{git(self.root, 'rev-parse', 'HEAD')},vendor/lib")
        specs = pathspecs(self.root, (['src', 'vendor/lib/apple'], ['vendor/lib/README.md']))
        self.assertIn(':(literal)vendor/lib', specs)
        self.assertIn(':(exclude,glob)vendor/lib/README.md', specs)
        self.assertIsNone(declared_source(self.root / 'docs'))


if __name__ == '__main__':
    unittest.main()
