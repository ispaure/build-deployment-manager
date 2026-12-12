# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Local prerequisite inspection uses the explicitly selected interpreter."""
import os
import sys
import unittest

from build_manager.interpreter_probe import inspect_python


class LocalInterpreterTests(unittest.TestCase):
    def test_actual_interpreter_reports_architecture_and_packages(self):
        report = inspect_python(sys.executable, ('PySide6',))
        self.assertTrue(report['architecture'])
        # The child reports a normalized path; the parent may have been started as .../Python/../.venv.
        self.assertEqual(os.path.normpath(report['executable']), os.path.normpath(sys.executable))
        self.assertTrue(report['packages']['PySide6'])

    def test_missing_interpreter_and_package_fail_without_fallback(self):
        with self.assertRaisesRegex(ValueError, 'Python is missing'):
            inspect_python('/missing/python')
        with self.assertRaisesRegex(ValueError, 'required package'):
            inspect_python(sys.executable, ('nonexistent-manager-contract-package',))
