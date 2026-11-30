"""Drive contract-declared AXI4-Lite register actions."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from ..._shared.drive import LifecycleDriveError


async def drive_control_plane_sequence(
    dut: Any,
    clock_name: str,
    control_group: Mapping[str, Any],
    sequence: Mapping[str, Any],
    actions: list[Mapping[str, Any]],
    *,
    resolve_value_from: Callable[[Mapping[str, Any]], int],
    response_stall_cycles: int = 0,
    protocol_probe_plan: Mapping[str, bool] | None = None,
    timeout_cycles: int = 262_144,
) -> None:
    """Drive one `job_start`/`job_complete` action list to completion over a
    real AXI4-Lite control bus, via `cocotbext-axi`'s own `AxiLiteMaster`
    (this accelerator is the *subordinate*/slave on this bus, the opposite
    role from every other AXI4-Lite driving this tool does elsewhere -- so
    the memory-job drivers in `protocol/components/axi4_lite/driver.py`, which
    all act as the slave/memory side, do not apply here).

    `resolve_value_from` turns one `write_reg` action's structured
    `value_from` (`{data_object, address_role, half}`) into the actual
    integer to write -- e.g. a data object's base address, split high/low.
    Never resolves what a `poll_field`/`write_field` writes; those are fixed,
    declared literals.

    A `poll_field` action re-issues its read back-to-back (no artificial
    delay between attempts) until the bit matches, bounded only by
    `timeout_cycles` and the bus's own minimum AR->R latency -- see
    `control_plane_sequence_design.md`'s note on why this, not an arbitrary
    polling interval, is the tightest bound a register-polled completion can
    ever get on a black-box control interface.
    """

    from cocotbext.axi import AxiLiteBus
    from cocotbext.axi.axil_channels import AxiLiteReadBus, AxiLiteWriteBus
    from cocotbext.axi.axil_master import AxiLiteMaster

    from multigent.verifier_tool.protocol._shared.bus_binding import bind_channel_bus
    channels = control_group.get("channels", {})
    aw, w, b = (channels[name] for name in ("write_address", "write_data", "write_response"))
    ar, r = (channels[name] for name in ("read_address", "read_data"))
    write_bus = AxiLiteWriteBus(
        aw=bind_channel_bus(dut, aw), w=bind_channel_bus(dut, w), b=bind_channel_bus(dut, b)
    )
    read_bus = AxiLiteReadBus(ar=bind_channel_bus(dut, ar), r=bind_channel_bus(dut, r))
    bus = AxiLiteBus(write=write_bus, read=read_bus)
    clock = getattr(dut, clock_name)
    master = AxiLiteMaster(bus, clock)

    if response_stall_cycles < 0:
        raise LifecycleDriveError("response_stall_cycles must be nonnegative")

    async def _stall_first_response(sink: Any, valid_name: str) -> None:
        # Begin counting only after the subordinate raises VALID. A fixed
        # delay from the action start would usually expire before B/R exists.
        from cocotb.triggers import FallingEdge

        remaining = response_stall_cycles
        while remaining:
            await FallingEdge(clock)
            if int(getattr(dut, valid_name).value):
                remaining -= 1
        sink.ready.value = 1
        sink.pause = False

    stall_tasks = []
    if response_stall_cycles:
        import cocotb

        for sink, channel, actions_for_channel in (
            (master.write_if.b_channel, b, {"write_reg", "write_field"}),
            (master.read_if.r_channel, r, {"read_reg", "poll_field"}),
        ):
            if not any(str(action["op"]) in actions_for_channel for action in actions):
                continue
            sink.pause = True
            stall_tasks.append(cocotb.start_soon(_stall_first_response(sink, str(channel["valid"]))))

    data_width_bytes = int(w["widths"]["data"]) // 8
    registers = sequence["registers"]

    for action in actions:
        op = str(action["op"])
        register = registers[str(action["register"])]
        address = int(register["address"])
        if op == "write_reg":
            value = int(resolve_value_from(action["value_from"]))
            await master.write(address, value.to_bytes(data_width_bytes, "little"))
        elif op == "write_field":
            bit = int(register["fields"][str(action["field"])]["bit"])
            value = (int(action["value"]) & 1) << bit
            await master.write(address, value.to_bytes(data_width_bytes, "little"))
        elif op == "read_reg":
            await master.read(address, data_width_bytes)
        elif op == "poll_field":
            bit = int(register["fields"][str(action["field"])]["bit"])
            expected = int(action["expected"]) & 1
            from cocotb.triggers import RisingEdge

            for _ in range(timeout_cycles):
                data = await master.read(address, data_width_bytes)
                observed = (int.from_bytes(bytes(data), "little") >> bit) & 1
                if observed == expected:
                    break
                await RisingEdge(clock)
            else:
                raise LifecycleDriveError(
                    f"poll_field {action['register']}.{action['field']} did not reach "
                    f"{expected} within {timeout_cycles} cycles"
                )
        else:
            raise LifecycleDriveError(f"unsupported control_plane_sequence action {op!r}")
    for task in stall_tasks:
        await task
    if protocol_probe_plan and any(protocol_probe_plan.values()):
        from multigent.verifier_tool.protocol.components.axi4_lite.control_probes import (
            drive_axi_lite_control_probes,
        )

        pointer_actions = [
            action for action in sequence["job_start"]["actions"]
            if action.get("op") == "write_reg"
            and isinstance(action.get("value_from"), Mapping)
            and action["value_from"].get("half") == "low"
            and "data_object" in action["value_from"]
        ]
        if not pointer_actions:
            raise LifecycleDriveError(
                "AXI4-Lite control probes need a declared data-object pointer register"
            )
        pointer = pointer_actions[0]
        register = registers[str(pointer["register"])]
        await drive_axi_lite_control_probes(
            master,
            pointer_address=int(register["address"]),
            pointer_value=int(resolve_value_from(pointer["value_from"])),
            data_width_bytes=data_width_bytes,
            plan=protocol_probe_plan,
        )
