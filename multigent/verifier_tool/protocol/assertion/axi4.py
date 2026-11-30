"""Compatibility import for the original protocol module path."""

import sys

from ..components.axi4 import assertion

sys.modules[__name__] = assertion
