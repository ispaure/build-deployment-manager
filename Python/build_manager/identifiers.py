# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The identifier grammar shared by phases, fields, suites, journeys and owners.

A leaf module with no Manager imports, so any headless module can use it.
"""
import re

IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*')


def is_identifier(value):
    """Return True for a string such as ``build-ios`` or ``suite.v2``: letters/digits first, then ``_.-``."""
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None
