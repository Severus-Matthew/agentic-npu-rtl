"""Directed and randomized scenarios for axi4_stream."""

from __future__ import annotations

from random import Random
from typing import Any, Mapping

from ..._shared.scenario_support import common_channel_scenarios, select_targets


def directed_scenarios(
    group: Mapping[str, Any], plan: Mapping[str, Any]
) -> list[dict[str, Any]]:
    result = common_channel_scenarios(group, plan)
    channel = group["channels"]["stream"]
    fields = channel["fields"]
    targets = select_targets(
        plan,
        group=group["name"],
        templates={
            "axis_packet_length",
            "axis_keep_pattern",
            "axis_stall_position",
            "axis_back_to_back_packets",
            "axis_sideband_partition",
        },
    )
    packets = [
        {"name": "single_full", "beats": 1, "keep": "full", "stalls": {}},
        {"name": "multi_full", "beats": 4, "keep": "full", "stalls": {}},
        {"name": "partial_last", "beats": 3, "keep": "partial_last", "stalls": {}},
    ]
    if channel.get("ready") not in {None, ""}:
        packets.extend(
            [
                {"name": "stall_first", "beats": 3, "keep": "full", "stalls": {0: 3}},
                {"name": "stall_middle", "beats": 3, "keep": "full", "stalls": {1: 3}},
                {"name": "stall_last", "beats": 3, "keep": "full", "stalls": {2: 3}},
                {"name": "long_stall", "beats": 2, "keep": "full", "stalls": {0: 6}},
            ]
        )
    for packet in packets:
        result.append(
            {
                "id": f"{group['name']}.stream.{packet['name']}",
                "kind": "axi4_stream_packet",
                **packet,
                "sidebands": {
                    field: [0, 1] for field in ("id", "dest", "user") if field in fields
                },
                "coverage_targets": targets,
            }
        )
    if "last" in fields:
        result.extend(
            {
                "id": f"{group['name']}.stream.packets_{spacing}",
                "kind": "axi4_stream_packet_pair",
                "packet_beats": [1, 2],
                "spacing": spacing,
                "coverage_targets": targets,
            }
            for spacing in ("no_gap", "with_gap")
        )
    return result


def random_parameters(group: Mapping[str, Any], rng: Random) -> dict[str, Any]:
    beats = rng.randint(1, 32)
    return {
        "beats": beats,
        "partial_last": bool(rng.getrandbits(1)),
        "stall_positions": sorted(
            {rng.randrange(0, beats) for _ in range(rng.randint(0, 5))}
        ),
        "stall_cycles": rng.randint(0, 12),
    }
