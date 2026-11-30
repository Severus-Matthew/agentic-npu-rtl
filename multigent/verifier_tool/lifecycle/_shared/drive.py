"""Shared simulator error and clock wait for lifecycle drivers."""

from __future__ import annotations

from typing import Any

from ...protocol.components.ready_valid.driver import ProtocolDriveError


class LifecycleDriveError(ProtocolDriveError):
    """A lifecycle action cannot be executed safely."""


async def wait_clock_cycles(dut: Any, clock_name: str, cycles: int) -> None:
    from cocotb.triggers import RisingEdge

    if cycles < 0:
        raise LifecycleDriveError("cycles must be nonnegative")
    clock = getattr(dut, str(clock_name))
    for _ in range(cycles):
        await RisingEdge(clock)
