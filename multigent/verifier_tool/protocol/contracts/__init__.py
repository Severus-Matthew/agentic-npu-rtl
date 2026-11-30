"""Static contract rules for AXI protocol profiles."""

from ..components.axi4 import contract as axi4
from ..components.axi4_lite import contract as axi4_lite
from ..components.axi4_stream import contract as axi4_stream

AXI_CONTRACTS = {"axi4": axi4, "axi4_lite": axi4_lite, "axi4_stream": axi4_stream}
