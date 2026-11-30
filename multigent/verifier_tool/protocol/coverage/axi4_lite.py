"""Compatibility import for the original protocol module path."""

import sys

from ..components.axi4_lite import coverage

sys.modules[__name__] = coverage
