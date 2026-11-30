"""Directed and randomized scenarios for axi4."""

from __future__ import annotations

from ....feature_plan import build_protocol_feature_plan
from ....pool.role_pool.standard_protocols import compile_standard_protocol_plan
from ...coverage.plan import build_interface_coverage_plan
from random import Random
from typing import Any, Mapping

from ..._shared.scenario_support import common_channel_scenarios, select_targets


def _axi_address_cases(
    group: Mapping[str, Any], channel_kind: str
) -> list[dict[str, int]]:
    if channel_kind not in group["channels"]:
        return []
    data_kind = "write_data" if channel_kind == "write_address" else "read_data"
    data_width = group["channels"].get(data_kind, {}).get("widths", {}).get("data")
    bus_bytes = int(data_width) // 8 if isinstance(data_width, int) else 1
    full_size = max(0, bus_bytes.bit_length() - 1)
    narrow_size = max(0, full_size - 1)
    boundary_start = 0x1000 - (16 << full_size)
    return [
        {"addr": 0x0000, "len": 0, "size": 0, "burst": 1},
        {"addr": 0x0020, "len": 3, "size": full_size, "burst": 0},
        {"addr": 0x0040, "len": 3, "size": narrow_size, "burst": 1},
        {"addr": 0x0080, "len": 1, "size": full_size, "burst": 2},
        {"addr": 0x0100, "len": 3, "size": full_size, "burst": 2},
        {"addr": 0x0200, "len": 7, "size": full_size, "burst": 2},
        {"addr": 0x0400, "len": 15, "size": full_size, "burst": 2},
        {"addr": 0x0800, "len": 16, "size": 0, "burst": 1},
        {"addr": 0x0800, "len": 255, "size": 0, "burst": 1},
        {"addr": 0x0001, "len": 3, "size": full_size, "burst": 1},
        {"addr": boundary_start, "len": 15, "size": full_size, "burst": 1},
    ]


def directed_scenarios(
    group: Mapping[str, Any], plan: Mapping[str, Any]
) -> list[dict[str, Any]]:
    result = common_channel_scenarios(group, plan)
    target_set = select_targets(
        plan,
        group=group["name"],
        templates={
            "axi4_burst_type",
            "axi4_burst_length",
            "axi4_transfer_size",
            "axi4_alignment",
            "axi4_4k_boundary",
            "axi4_write_strobe",
            "axi4_write_channel_order",
            "axi4_response_code",
            "axi4_outstanding_depth",
            "axi4_sideband_partition",
        },
    )
    for address_kind in ("write_address", "read_address"):
        for index, descriptor in enumerate(_axi_address_cases(group, address_kind)):
            result.append(
                {
                    "id": f"{group['name']}.{address_kind}.legal_burst_{index:02d}",
                    "kind": "axi4_transaction",
                    "protocol_channel": address_kind,
                    "address": descriptor,
                    "data_pattern": "incrementing_bytes",
                    "write_strobes": (
                        ["full", "sparse", "all_zero"]
                        if address_kind == "write_address"
                        else []
                    ),
                    "response": "okay",
                    "coverage_targets": target_set,
                }
            )
    if {"write_address", "write_data"} <= set(group["channels"]):
        data_width = group["channels"]["write_data"].get("widths", {}).get("data")
        bus_bytes = int(data_width) // 8 if isinstance(data_width, int) else 1
        full_size = max(0, bus_bytes.bit_length() - 1)
        for order in ("address_first", "data_first", "same_cycle"):
            result.append(
                {
                    "id": f"{group['name']}.write.{order}",
                    "kind": "axi4_write_channel_order",
                    "order": order,
                    "address": {"addr": 0x100, "len": 0, "size": full_size, "burst": 1},
                    "beats": [{"data": 0xA5A5A5A5, "strb": "full", "last": 1}],
                    "coverage_targets": target_set,
                }
            )
        result.append(
            {
                "id": f"{group['name']}.write.multiple_outstanding_same_id",
                "kind": "axi4_outstanding",
                "requests": 3,
                "ids": [0, 0, 0],
                "hold_responses": True,
                "coverage_targets": target_set,
            }
        )
        if "id" in group["channels"]["write_address"]["fields"]:
            result.append(
                {
                    "id": f"{group['name']}.write.multiple_outstanding_ids",
                    "kind": "axi4_outstanding",
                    "requests": 3,
                    "ids": [0, 1, 2],
                    "hold_responses": True,
                    "coverage_targets": target_set,
                }
            )
    return result


def resolved_operation_transport_variants(
    interface: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Compile reusable timing/address parameters from required protocol features.

    The operation campaign remains responsible for executing these with its
    protocol-specific driver. This function does not know an accelerator name
    or signal spelling and never assumes a planned scenario earned coverage.
    """

    coverage_plan = build_interface_coverage_plan(interface)
    feature_plan = build_protocol_feature_plan(coverage_plan)
    standard_groups = compile_standard_protocol_plan(interface).get("groups", [])
    write_address_names = {
        str(group["channels"]["write_address"]["name"])
        for group in standard_groups
        if group.get("profile") == "axi4"
        and group.get("endpoint_role") == "manager"
        and "write_address" in group.get("channels", {})
    }
    output_channels = {
        str(channel.get("name", ""))
        for channel in interface.get("channels", [])
        if isinstance(channel, Mapping)
        and channel.get("direction") == "output"
        and channel.get("protocol_profile") in {"axi4", "axi4_lite"}
    }
    stall_lengths: set[int] = set()
    simultaneous = False
    for feature in feature_plan.get("features", []):
        if str(feature.get("scope_name", "")) not in output_channels:
            continue
        kind = str(feature.get("kind", ""))
        for scenario in feature.get("stimulus", {}).get("scenarios", []):
            schedule = scenario.get("schedule", {})
            if kind == "stall_stability":
                length = int(schedule.get("stall_cycles", 0))
                if length > 0:
                    stall_lengths.add(length)
            elif schedule.get("arrival_order") == "simultaneous":
                simultaneous = True

    variants = [
        {"stall_cycles": 0, "simultaneous": False, "tail_beats": None},
        *(
            {"stall_cycles": length, "simultaneous": False, "tail_beats": None}
            for length in sorted(stall_lengths)
        ),
    ]
    if simultaneous:
        variants.append({"stall_cycles": 0, "simultaneous": True, "tail_beats": None})

    required_length_bins = {
        str(bin_spec["name"])
        for obligation in coverage_plan.get("obligations", [])
        if obligation.get("template") == "axi4_burst_length"
        and obligation.get("bindings", {}).get("endpoint_role") == "manager"
        for bin_spec in obligation.get("bins", [])
        if bin_spec.get("required", True)
    }
    for bin_name, tail_beats in (("single", 1), ("two_to_sixteen", 8)):
        if bin_name in required_length_bins:
            variants.append(
                {"stall_cycles": 0, "simultaneous": False, "tail_beats": tail_beats}
            )
    if any(
        obligation.get("template") == "axi4_write_channel_order"
        and obligation.get("bindings", {}).get("endpoint_role") == "manager"
        and any(
            bin_spec["name"] == "address_first" and bin_spec.get("required", True)
            for bin_spec in obligation.get("bins", [])
        )
        for obligation in coverage_plan.get("obligations", [])
    ):
        variants.append(
            {
                "stall_cycles": 0,
                "simultaneous": False,
                "tail_beats": None,
                "write_data_stall_cycles": 8,
            }
        )
    if any(
        obligation.get("template") == "stall_stability"
        and obligation.get("scope_name") in write_address_names
        and any(
            bin_spec["name"] == "one_cycle_stall" and bin_spec.get("required", True)
            for bin_spec in obligation.get("bins", [])
        )
        for obligation in coverage_plan.get("obligations", [])
    ):
        variants.append(
            {
                "stall_cycles": 0,
                "simultaneous": False,
                "tail_beats": None,
                "write_address_one_cycle_probe": True,
            }
        )
    return variants


def random_parameters(group: Mapping[str, Any], rng: Random) -> dict[str, Any]:
    burst = rng.choice((0, 1, 2))
    data_channel = group["channels"].get("write_data") or group["channels"].get(
        "read_data"
    )
    data_width = data_channel.get("widths", {}).get("data") if data_channel else None
    bus_bytes = int(data_width) // 8 if isinstance(data_width, int) else 1
    size = rng.randint(0, max(0, bus_bytes.bit_length() - 1))
    beats = (
        rng.choice((2, 4, 8, 16))
        if burst == 2
        else (
            rng.randint(1, min(256, 0x1000 >> size))
            if burst == 1
            else rng.randint(1, 16)
        )
    )
    span = beats << size
    address = rng.randrange(0, max(1, 0x1000 - span + 1))
    if burst == 2:
        address -= address % (1 << size)
    return {
        "burst": burst,
        "len": beats - 1,
        "size": size,
        "addr": address,
        "stall_cycles": rng.randint(0, 12),
    }
