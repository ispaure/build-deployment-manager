"""A holder, ticket or lease file that another process removes mid-read reads as no file."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from build_manager import profiles, work_queue


class VanishingReadTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def vanish_on_read(self, path):
        """Patch Path.read_text so that ``path`` is removed just before it is read, as a release does."""
        real = Path.read_text

        def read_text(self, *args, **kwargs):
            if self == path:
                os.unlink(self)
            return real(self, *args, **kwargs)
        return mock.patch.object(Path, 'read_text', read_text)

    def test_a_file_removed_between_finding_and_reading_it_is_empty(self):
        holder = self.root / 'resources' / 'abc.1.holder.json'
        profiles.save_json(holder, dict(schema=1, values=dict(pid=os.getpid(), project='Game')))
        self.assertTrue(holder.exists())  # it was there when the caller looked
        with self.vanish_on_read(holder):
            self.assertEqual(profiles.load_profile(holder), {})
        self.assertEqual(profiles.load_profile(self.root / 'missing' / 'x.json'), {})

    def test_a_present_file_still_reads_and_a_bad_one_still_fails(self):
        path = self.root / 'state.json'
        profiles.save_json(path, dict(schema=1, values=dict(a=1)))
        self.assertEqual(profiles.load_profile(path), dict(a=1))
        path.write_text('{"schema": 1, "values":')
        with self.assertRaises(ValueError):
            profiles.load_profile(path)

    def test_counting_holders_survives_a_slot_released_mid_count(self):
        queue = work_queue.Ticket(self.root, project='Game')
        live = queue._holder('compile', 0)
        gone = queue._holder('compile', 1)
        for path in (live, gone):
            profiles.save_json(path, dict(schema=1, values=dict(pid=os.getpid(), project='Game')))
        with self.vanish_on_read(gone):
            self.assertEqual(queue._held('compile', [0, 1]), {'Game': 1})
        self.assertEqual(json.loads(live.read_text())['values']['project'], 'Game')


if __name__ == '__main__':
    unittest.main()
