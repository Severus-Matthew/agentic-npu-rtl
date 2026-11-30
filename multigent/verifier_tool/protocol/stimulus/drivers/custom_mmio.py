"""Compatibility import for the original protocol module path."""

import sys

from multigent.verifier_tool.protocol.components.custom_mmio import driver

sys.modules[__name__] = driver
