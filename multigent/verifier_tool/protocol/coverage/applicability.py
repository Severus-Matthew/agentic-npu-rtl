"""Compatibility import for the original protocol module path."""

import sys

from .._shared import applicability

sys.modules[__name__] = applicability
