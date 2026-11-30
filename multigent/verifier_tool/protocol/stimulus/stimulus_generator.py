"""Generate legal, role-bound protocol scenarios without interpreting names."""

from __future__ import annotations

import random
from typing import Any, Mapping

from multigent.verifier_tool.protocol.coverage.plan import build_interface_coverage_plan
from multigent.verifier_tool.feature_plan import build_protocol_feature_plan
from multigent.verifier_tool.pool.feature_plans.compiler import (
    compile_stimulus_feature_plan,
)
from multigent.verifier_tool.pool.role_pool.protocol_semantics import (
    compile_protocol_semantics,
)


from ..components.axi4 import stimulus as axi4
from ..components.axi4_lite import stimulus as axi4_lite
from ..components.axi4_stream import stimulus as axi4_stream
from ..components.axi4.stimulus import resolved_operation_transport_variants as resolved_operation_transport_variants
from ..components.axi4_lite.stimulus import resolved_control_plane_probe_plan as resolved_control_plane_probe_plan
from ..components.ready_valid.stimulus import build_ready_valid_group
from .._shared.scenario_support import ProtocolStimulusGenerationError, common_channel_scenarios


__all__ = [
    "ProtocolStimulusGenerationError",
    "build_protocol_stimulus_plan",
    "generate_random_protocol_scenarios",
    "resolved_control_plane_probe_plan",
    "resolved_operation_transport_variants",
]

_AXI_STIMULUS = {"axi4": axi4, "axi4_lite": axi4_lite, "axi4_stream": axi4_stream}


def build_protocol_stimulus_plan(interface: Mapping[str, Any]) -> dict[str, Any]:
    """Return exhaustive directed scenarios for every mapped standard group."""

    coverage_plan = build_interface_coverage_plan(interface)
    feature_plan = build_protocol_feature_plan(coverage_plan)
    compiled_stimulus = compile_stimulus_feature_plan(feature_plan)
    groups = coverage_plan.get("standard_protocol_plan", {}).get("groups", [])
    generated = []
    for group in groups:
        profile = str(group["profile"])
        component = _AXI_STIMULUS.get(profile)
        if component:
            scenarios = component.directed_scenarios(group, coverage_plan)
        elif profile == "custom_mmio":
            scenarios = common_channel_scenarios(group, coverage_plan)
        else:
            raise ProtocolStimulusGenerationError(
                f"no directed scenario builder for protocol profile {profile!r}"
            )
        generated.append(
            {
                "name": group["name"],
                "profile": profile,
                "endpoint_role": group["endpoint_role"],
                "channels": group["channels"],
                "scenarios": scenarios,
            }
        )
    generic = build_ready_valid_group(interface, coverage_plan)
    if generic is not None:
        generated.append(generic)
    event_protocols = []
    for profile in compile_protocol_semantics(interface).get("profiles", []):
        input_transactions = [
            dict(transaction)
            for transaction in profile.get("transactions", [])
            if transaction.get("source_drive") is not None
        ]
        if not input_transactions:
            continue
        event_protocols.append(
            {
                "name": str(profile["name"]),
                "protocol_groups": list(profile.get("protocol_groups", [])),
                "clock": dict(profile.get("clock", {})),
                "driver_component_id": "protocol.driver.contract_event_source",
                "driver_entrypoint": (
                    "multigent.verifier_tool.protocol.components.ready_valid.driver:"
                    "drive_protocol_event_transactions"
                ),
                "transactions": input_transactions,
                "requirements": [
                    "drive every source field from the compiled source_drive binding",
                    "hold the presented transaction until its compiled accepted event is true",
                    "credit coverage only from runtime-observed compiled events",
                ],
            }
        )
    reset_scenarios = []
    for item in coverage_plan.get("obligations", []):
        if item.get("template") != "reset_behavior":
            continue
        reset_scenarios.append(
            {
                "id": f"reset.{item['scope_name']}.assert_release",
                "kind": "reset_sequence",
                "signal": item["bindings"]["signal"],
                "active_value": item["bindings"].get("active_value"),
                "asserted_cycles": 2,
                "post_release_idle_cycles": 2,
                "coverage_targets": [item["id"]],
                "requirements": [
                    "all mapped VALID signals are low while reset is active",
                    "discard pre-reset pending protocol state",
                    "sample asserted, deasserted, and release states",
                ],
            }
        )
    return {
        "schema_version": 2,
        "source": "verifier_tool role-bound protocol stimulus generator",
        "feature_plan": feature_plan,
        "compiled_stimulus": compiled_stimulus,
        "interface_contract": dict(interface),
        "global_scenarios": reset_scenarios,
        "groups": generated,
        "event_protocols": event_protocols,
        "execution_contract": [
            "testbench drives only DUT input signals and observes DUT output signals",
            "all source fields remain stable from presentation through the accepting edge",
            "scenario completion is measured from actual VALID&&READY transfers",
            "coverage is credited only by runtime observations, never by scenario labels",
        ],
    }


def generate_random_protocol_scenarios(
    interface: Mapping[str, Any], count: int, *, seed: int = 0
) -> list[dict[str, Any]]:
    """Generate reproducible legal randomized traffic parameters for stress tests."""

    if count < 0:
        raise ProtocolStimulusGenerationError("count must be nonnegative")
    base = build_protocol_stimulus_plan(interface)
    rng = random.Random(seed)
    result: list[dict[str, Any]] = []
    for group in base["groups"]:
        for index in range(count):
            profile = group["profile"]
            component = _AXI_STIMULUS.get(profile)
            if component:
                parameters = component.random_parameters(group, rng)
            elif profile in {"custom_mmio", "ready_valid"}:
                parameters = {
                    "arrival_order": rng.choice(
                        ("simultaneous", "valid_before_ready", "ready_before_valid")
                    ),
                    "stall_cycles": rng.randint(0, 12),
                }
            else:
                raise ProtocolStimulusGenerationError(
                    f"no randomized scenario builder for protocol profile {profile!r}"
                )
            result.append(
                {
                    "id": f"{group['name']}.random.{seed}.{index}",
                    "kind": f"{profile}_random",
                    "protocol_group": group["name"],
                    "parameters": parameters,
                }
            )
    return result
