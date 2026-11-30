"""Directed and randomized scenarios for axi4_lite."""

from __future__ import annotations

from ....pool.role_pool.standard_protocols import compile_standard_protocol_plan
from ...coverage.plan import build_interface_coverage_plan
from random import Random
from typing import Any, Mapping

from ..._shared.scenario_support import (
    ProtocolStimulusGenerationError,
    common_channel_scenarios,
    select_targets,
)


def directed_scenarios(
    group: Mapping[str, Any], plan: Mapping[str, Any]
) -> list[dict[str, Any]]:
    result = common_channel_scenarios(group, plan)
    targets = select_targets(
        plan,
        group=group["name"],
        templates={
            "axi_lite_write_channel_order",
            "axi_lite_write_strobe",
            "axi_lite_response_code",
            "axi_lite_read_write_concurrency",
            "axi_lite_address_partition",
            "axi_lite_protection_partition",
            "axi_lite_outstanding_depth",
        },
    )
    for order in ("address_first", "data_first", "same_cycle"):
        for strobe in ("all_zero", "sparse", "full"):
            result.append(
                {
                    "id": f"{group['name']}.write.{order}.{strobe}",
                    "kind": "axi4_lite_write",
                    "order": order,
                    "addr": 0x10,
                    "data": 0xA5A55A5A,
                    "strb": strobe,
                    "response": "okay",
                    "coverage_targets": targets,
                }
            )
    if {"write_address", "read_address"} <= set(group["channels"]):
        result.extend(
            {
                "id": f"{group['name']}.concurrency.{mode}",
                "kind": "axi4_lite_read_write_concurrency",
                "mode": mode,
                "write_addr": 0x10,
                "read_addr": 0x10,
                "coverage_targets": targets,
            }
            for mode in ("write_only_cycle", "read_only_cycle", "simultaneous")
        )
        for channel_kind in ("write_address", "read_address"):
            for label, address in (
                ("zero", 0),
                ("aligned", 0x10),
                ("unaligned", 0x11),
                ("page_edge_low", 0x1000),
                ("page_edge_high", 0x1FFC),
            ):
                result.append(
                    {
                        "id": f"{group['name']}.{channel_kind}.address_{label}",
                        "kind": "axi4_lite_address",
                        "protocol_channel": channel_kind,
                        "addr": address,
                        "prot_values": (
                            [0, 1, 7]
                            if "prot" in group["channels"][channel_kind]["fields"]
                            else []
                        ),
                        "coverage_targets": targets,
                    }
                )
        result.append(
            {
                "id": f"{group['name']}.multiple_outstanding",
                "kind": "axi4_lite_outstanding",
                "requests": [
                    {"kind": "write", "addr": 0x10},
                    {"kind": "read", "addr": 0x14},
                    {"kind": "write", "addr": 0x18},
                ],
                "hold_responses": True,
                "preserve_response_order": True,
                "coverage_targets": targets,
            }
        )
    return result


def resolved_control_plane_probe_plan(
    interface: Mapping[str, Any],
    protocol_group: str,
) -> dict[str, Any]:
    """Select non-destructive AXI4-Lite register probes from required bins.

    The actual register/address is supplied by the lifecycle command contract;
    this protocol planner only selects reusable bus behaviors. In particular,
    it never guesses that an arbitrary unmapped address is harmless.
    """

    required = {
        (
            str(obligation["template"]),
            str(bin_spec["name"]),
            str(obligation.get("bindings", {}).get("protocol_channel", "")),
        )
        for obligation in build_interface_coverage_plan(interface).get(
            "obligations", []
        )
        if obligation.get("bindings", {}).get("protocol_group") == protocol_group
        and obligation.get("bindings", {}).get("endpoint_role") == "subordinate"
        for bin_spec in obligation.get("bins", [])
        if bin_spec.get("required", True)
    }
    groups = compile_standard_protocol_plan(interface).get("groups", [])
    control = next(
        (
            group
            for group in groups
            if group.get("name") == protocol_group
            and group.get("profile") == "axi4_lite"
        ),
        None,
    )
    if control is None:
        raise ProtocolStimulusGenerationError(
            f"{protocol_group!r} is not a resolved AXI4-Lite group"
        )
    channel_names = {
        kind: str(channel["name"])
        for kind, channel in control.get("channels", {}).items()
    }
    stall_bins = {
        (str(obligation["scope_name"]), str(bin_spec["name"]))
        for obligation in build_interface_coverage_plan(interface).get(
            "obligations", []
        )
        if obligation.get("template") == "stall_stability"
        for bin_spec in obligation.get("bins", [])
        if bin_spec.get("required", True)
    }
    result = {
        "unaligned_write": ("axi_lite_address_partition", "unaligned", "write_address")
        in required,
        "unaligned_read": ("axi_lite_address_partition", "unaligned", "read_address")
        in required,
        "sparse_strobe": ("axi_lite_write_strobe", "sparse", "write_data") in required,
        "zero_strobe": ("axi_lite_write_strobe", "all_zero", "write_data") in required,
        "concurrent_read_write": ("axi_lite_read_write_concurrency", "simultaneous", "")
        in required,
        "multiple_outstanding": ("axi_lite_outstanding_depth", "multiple", "")
        in required,
    }
    result["response_stall_lengths"] = {
        kind: tuple(
            length
            for name, length in (
                ("one_cycle_stall", 1),
                ("long_stall", 8),
            )
            if (channel_names.get(kind), name) in stall_bins
        )
        for kind in ("write_response", "read_data")
    }
    return result


def random_parameters(group: Mapping[str, Any], rng: Random) -> dict[str, Any]:
    data_channel = group["channels"].get("write_data") or group["channels"].get(
        "read_data"
    )
    data_width = data_channel.get("widths", {}).get("data") if data_channel else 32
    return {
        "addr": rng.randrange(0, 0x1000),
        "data": rng.getrandbits(int(data_width) if isinstance(data_width, int) else 32),
        "strb_pattern": rng.choice(("all_zero", "sparse", "full")),
        "order": rng.choice(("address_first", "data_first", "same_cycle")),
        "stall_cycles": rng.randint(0, 12),
    }
