"""Compatibility import for the original protocol module path."""

import sys

from .._shared import axi_addressing

sys.modules[__name__] = axi_addressing
