"""Compatibility import for the original protocol module path."""

import sys

from ..components.axi4_stream import packet_length

sys.modules[__name__] = packet_length
