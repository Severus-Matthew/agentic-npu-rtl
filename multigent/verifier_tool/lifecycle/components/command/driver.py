"""Drive a ready/valid command and observe its acceptance."""

from __future__ import annotations

from typing import Any, Mapping

from ....protocol.components.ready_valid.driver import drive_protocol_transfers
from ..._shared.drive import LifecycleDriveError


def _command_channel(command: Mapping[str, Any]) -> dict[str, Any]:
    signals = command.get("signals", {})
    metadata_fields = {
        str(item.get("signal", "")): str(item.get("signal", ""))
        for item in command.get("metadata_fields", [])
        if isinstance(item, Mapping) and str(item.get("signal", ""))
    }
    return {
        "name": str(command.get("channel", "")),
        "direction": "input",
        "valid": str(signals.get("valid", "")),
        "ready": str(signals.get("ready", "")),
        "fields": {"payload": str(signals.get("payload", "")), **metadata_fields},
    }


async def drive_accepted_command(
    dut: Any,
    clock_name: str,
    command: Mapping[str, Any],
    value: int,
    *,
    metadata_values: Mapping[str, int] | None = None,
    timeout_cycles: int = 4096,
    accepted_event: Any | None = None,
) -> int:
    metadata_values = {
        str(name): int(field_value)
        for name, field_value in (metadata_values or {}).items()
    }
    known_metadata = {
        str(item.get("signal", ""))
        for item in command.get("metadata_fields", [])
        if isinstance(item, Mapping)
    }
    unknown = sorted(set(metadata_values) - known_metadata)
    if unknown:
        raise LifecycleDriveError(f"command metadata has unmapped signals {unknown}")
    accepted = await drive_protocol_transfers(
        dut,
        clock_name,
        _command_channel(command),
        ({"payload": int(value), **metadata_values},),
        timeout_cycles=timeout_cycles,
        accepted_event=accepted_event,
    )
    if len(accepted) != 1:
        raise LifecycleDriveError("command driver did not observe exactly one acceptance")
    return int(accepted[0]["payload"])


async def drive_accepted_command_on_reset_release(
    dut: Any,
    clock_name: str,
    reset_name: str,
    reset_active_value: int,
    command: Mapping[str, Any],
    value: int,
    *,
    metadata_values: Mapping[str, int] | None = None,
    asserted_cycles: int = 2,
    settle_timer_ps: int = 1,
    accepted_event: Any | None = None,
) -> int:
    """Present a command with READY in the reset-release sampling window."""

    from cocotb.triggers import FallingEdge, RisingEdge, Timer

    if reset_active_value not in {0, 1}:
        raise LifecycleDriveError("reset_active_value must be 0 or 1")
    if asserted_cycles < 1:
        raise LifecycleDriveError("asserted_cycles must be positive")
    signals = command.get("signals", {})
    clock = getattr(dut, str(clock_name))
    reset = getattr(dut, str(reset_name))
    valid = getattr(dut, str(signals.get("valid", "")))
    ready = getattr(dut, str(signals.get("ready", "")))
    payload = getattr(dut, str(signals.get("payload", "")))
    metadata_fields = {
        str(item.get("signal", "")): getattr(dut, str(item.get("signal", "")))
        for item in command.get("metadata_fields", [])
        if isinstance(item, Mapping) and str(item.get("signal", ""))
    }
    metadata_values = {
        str(name): int(field_value)
        for name, field_value in (metadata_values or {}).items()
    }
    unknown = sorted(set(metadata_values) - set(metadata_fields))
    if unknown:
        raise LifecycleDriveError(f"command metadata has unmapped signals {unknown}")

    await FallingEdge(clock)
    # Match protocol.stimulus.drive_protocol_reset: the contract monitor
    # observes the pre-reset interface at this falling edge, then a synchronous
    # DUT receives reset on the following active edge.  Asserting immediately
    # here would make stale pre-reset outputs look like reset-value violations.
    await Timer(max(1, int(settle_timer_ps)), unit="ps")
    reset.value = reset_active_value
    valid.value = 0
    payload.value = 0
    for signal in metadata_fields.values():
        signal.value = 0
    for _ in range(asserted_cycles):
        await RisingEdge(clock)
        await FallingEdge(clock)

    payload.value = int(value)
    for name, signal in metadata_fields.items():
        signal.value = metadata_values.get(name, 0)
    valid.value = 1
    reset.value = 1 - reset_active_value
    await Timer(max(1, int(settle_timer_ps)), unit="ps")
    if not int(ready.value):
        raise LifecycleDriveError(
            "command READY was not asserted for the first post-reset accepting edge"
        )
    await RisingEdge(clock)
    if accepted_event is not None:
        accepted_event.set()
    await FallingEdge(clock)
    valid.value = 0
    payload.value = 0
    for signal in metadata_fields.values():
        signal.value = 0
    return int(value)
