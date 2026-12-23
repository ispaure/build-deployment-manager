# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""One identifier grammar for phases, fields, suites, journeys and recovery owners."""
import unittest

from build_manager.identifiers import IDENTIFIER, is_identifier


class IdentifierTests(unittest.TestCase):
    def test_grammar(self):
        for value in ('build', 'build-ios', 'suite.v2', 'a_b', '9lives', 'A'):
            with self.subTest(value=value):
                self.assertTrue(is_identifier(value))
        for value in ('', '-lead', '.hidden', '_private', 'has space', 'slash/name', 'tab\t', 'é', None, 3, b'build'):
            with self.subTest(value=value):
                self.assertFalse(is_identifier(value))

    def test_pattern_requires_a_full_match(self):
        self.assertIsNone(IDENTIFIER.fullmatch('build\n'))
        self.assertIsNotNone(IDENTIFIER.match('build ios'))


if __name__ == '__main__':
    unittest.main()
