"""Shared scenario selection and generation errors."""

from __future__ import annotations

from typing import Any, Mapping

from ...pool.feature_plans.catalog import load_protocol_feature_catalog


class ProtocolStimulusGenerationError(ValueError):
    """The frozen interface cannot produce a safe standard-protocol stimulus."""


def select_targets(
    plan: Mapping[str, Any], *, group: str, templates: set[str]
) -> list[str]:
    result = []
    for item in plan.get("obligations", []):
        bindings = item.get("bindings", {})
        if item.get("template") not in templates:
            continue
        if (
            bindings.get("protocol_group") == group
            or str(item.get("scope_name")) == group
        ):
            result.append(str(item["id"]))
    return sorted(result)


def common_channel_scenarios(
    group: Mapping[str, Any], plan: Mapping[str, Any]
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    catalog = load_protocol_feature_catalog()["features"]
    declared_scenarios = [
        dict(scenario)
        for feature_name in (
            "handshake_states",
            "handshake_arrival_order",
            "stall_stability",
        )
        for scenario in catalog[feature_name]["stimulus"].get("scenarios", [])
        if isinstance(scenario, Mapping)
    ]
    for kind, channel in group["channels"].items():
        common = {
            "protocol_channel": kind,
            "bindings": {
                "valid": channel["valid"],
                "ready": channel["ready"],
                "fields": dict(channel["fields"]),
            },
            "source_owner": "dut" if channel["direction"] == "output" else "testbench",
            "sink_owner": "testbench" if channel["direction"] == "output" else "dut",
            "coverage_targets": [
                str(item["id"])
                for item in plan.get("obligations", [])
                if item.get("scope_name") == channel["name"]
                and item.get("template")
                in {"handshake_states", "handshake_arrival_order", "stall_stability"}
            ],
        }
        for scenario in declared_scenarios:
            name = str(scenario.get("name", ""))
            schedule = dict(scenario.get("schedule", {}))
            if channel.get("ready") in {None, ""} and (
                schedule.get("arrival_order")
                in {"ready_before_valid", "valid_before_ready"}
                or int(schedule.get("stall_cycles", 0)) > 0
            ):
                continue
            result.append(
                {
                    "id": f"{group['name']}.{kind}.{name}",
                    "kind": "channel_schedule",
                    **common,
                    "schedule": schedule,
                    "requirements": [
                        "hold VALID and every mapped source field stable until transfer",
                        "count a transfer only on the active edge with VALID and READY high",
                    ],
                }
            )
    return result
