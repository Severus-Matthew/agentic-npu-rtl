"""Compatibility import for the original memory adapter module path."""

import sys

from ..._shared import operation_memory_adapter

sys.modules[__name__] = operation_memory_adapter
