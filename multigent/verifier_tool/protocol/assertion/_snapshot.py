"""Compatibility import for the original protocol module path."""

import sys

from .._shared import snapshot

sys.modules[__name__] = snapshot
