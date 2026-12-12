# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The developer module map lists every Manager module, so new modules get documented."""
from pathlib import Path
import re
import unittest


class ModuleMapTests(unittest.TestCase):
    def test_every_module_has_exactly_one_row(self):
        root = Path(__file__).resolve().parents[2]
        page = (root / 'docs/development/module-map.md').read_text(encoding='utf-8')
        rows = re.findall(r'^\| `([A-Za-z0-9_]+)` \|', page, re.M)
        modules = sorted(path.stem for path in (root / 'Python/build_manager').glob('*.py'))
        self.assertEqual(sorted(set(modules) - set(rows)), [], 'Add these modules to docs/development/module-map.md')
        self.assertEqual(sorted(set(rows) - set(modules)), [], 'Remove these stale rows from the module map')
        self.assertEqual(len(rows), len(set(rows)), 'Each module appears once')


if __name__ == '__main__':
    unittest.main()
