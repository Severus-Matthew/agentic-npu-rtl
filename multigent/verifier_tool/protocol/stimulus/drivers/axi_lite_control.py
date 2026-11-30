"""Compatibility import for the original protocol module path."""

import sys

from multigent.verifier_tool.protocol.components.axi4_lite import control_probes

sys.modules[__name__] = control_probes
