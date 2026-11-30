"""Compatibility import for the original protocol module path."""

import sys

from multigent.verifier_tool.protocol.components.axi4 import driver

sys.modules[__name__] = driver
