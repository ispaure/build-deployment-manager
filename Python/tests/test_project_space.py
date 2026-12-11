# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Project disk space is split into Git, saved runs, other tmp files and the checkout."""
import os
import tempfile
import unittest
from pathlib import Path

from build_manager.project_space import chart_data, project_space


class ProjectSpaceTests(unittest.TestCase):
    def test_categories_do_not_double_count_and_links_are_not_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / 'project'
            for relative, size in (('.git/objects/pack', 4000), ('tmp/build-manager/runs/one/result.json', 3000),
                                   ('tmp/cache/blob', 5000), ('src/main.py', 2000)):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'x' * size)
            outside = Path(directory) / 'tools'
            outside.mkdir()
            (outside / 'tool').write_bytes(b'x' * 6000)
            os.symlink(outside, root / 'src' / 'link')
            project, elsewhere = project_space(root, run_roots=[root / 'tmp/build-manager/runs'],
                                               outside=[('Tools', outside, 'cache')])
            parts = {part.label: part for part in project.children}
            self.assertEqual(list(parts), ['Git history', 'Saved runs', 'Other tmp files', 'Checkout files'])
            self.assertEqual(project.size, sum(part.size for part in parts.values()))
            self.assertEqual([child.label for child in parts['Saved runs'].children], ['tmp/build-manager/runs'])
            self.assertNotIn('build-manager', [child.label for child in parts['Other tmp files'].children])
            # The link is counted as a link, not as the 6 KB folder it points to.
            self.assertLess(parts['Checkout files'].size, 6000)
            self.assertEqual([node.label for node in elsewhere.children], ['Tools'])
            self.assertGreaterEqual(elsewhere.size, 6000)
            items, nodes, totals, key = chart_data(project)
            self.assertEqual(len(items), 4)
            self.assertEqual(totals[key], project.size)
            self.assertTrue(all(child in totals for child, _ in items))
            self.assertEqual([size for _, size in items], sorted((size for _, size in items), reverse=True))


if __name__ == '__main__':
    unittest.main()
