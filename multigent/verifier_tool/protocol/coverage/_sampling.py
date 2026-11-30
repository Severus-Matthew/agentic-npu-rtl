"""Compatibility import for the original protocol module path."""

import sys

from .._shared import sampling

sys.modules[__name__] = sampling
