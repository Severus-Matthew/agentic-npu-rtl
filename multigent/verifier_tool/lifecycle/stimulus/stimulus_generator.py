"""Generate reset, command-legality, job, abort, and recovery scenarios."""

from __future__ import annotations

from typing import Any, Mapping

from multigent.verifier_tool.feature_plan import build_lifecycle_feature_plan
from multigent.verifier_tool.pool.feature_plans.compiler import (
    compile_stimulus_feature_plan,
)
from multigent.verifier_tool.pool.lifecycle_policy_pool import policy_extension_request

from ..components.command.stimulus import command_scenarios
from ..components.reset.stimulus import idle_reset_scenario, recovery_scenarios


class LifecycleStimulusGenerationError(ValueError):
    """A lifecycle scenario cannot be resolved safely from the frozen metadata."""


def build_lifecycle_stimulus_plan(
    interface: Mapping[str, Any], operation_metadata: Mapping[str, Any]
) -> dict[str, Any]:
    resets = [
        item
        for item in interface.get("signals", [])
        if isinstance(item, Mapping) and item.get("role") == "reset"
    ]
    if len(resets) > 1:
        raise LifecycleStimulusGenerationError("lifecycle runner supports one frozen reset domain")
    feature_plan = build_lifecycle_feature_plan(interface, operation_metadata)
    compiled_stimulus = compile_stimulus_feature_plan(feature_plan)
    reset = dict(feature_plan.get("bindings", {}).get("reset", {}))
    active_value = reset.get("active_value")
    scenarios: list[dict[str, Any]] = []
    if reset:
        scenarios.append(idle_reset_scenario(reset))
    for operation in feature_plan.get("bindings", {}).get("operations", []):
        if not isinstance(operation, Mapping):
            continue
        name = str(operation.get("operation_name", ""))
        if operation.get("policy", {}).get("job_acceptance") == "stream_transfers":
            continue
        extension_fields = {
            field
            for field, value in operation.get("policy", {}).items()
            if policy_extension_request(value) is not None
        }
        command_channels = list(operation.get("commands", []))
        uses_control_plane = isinstance(
            operation.get("control_plane_sequence"), Mapping
        )
        if "job_acceptance" in extension_fields:
            scenarios.append(
                {
                    "id": f"lifecycle.{name}.command.verifier_extension",
                    "kind": "verifier_extension",
                    "request_id": policy_extension_request(
                        operation["policy"]["job_acceptance"]
                    ),
                    "reason": "job acceptance stimulus is Verifier-owned",
                }
            )
            command_channels = []
        elif len(command_channels) != 1 and not uses_control_plane:
            scenarios.append(
                {
                    "id": f"lifecycle.{name}.command.unresolved",
                    "kind": "metadata_blocker",
                    "reason": "operation needs exactly one command-accept channel",
                }
            )
            continue
        if uses_control_plane:
            scenarios.append(
                {
                    "id": f"lifecycle.{name}.command.control_plane_sequence",
                    "kind": "legal_control_plane_start",
                    "operation_name": name,
                    "actions": list(
                        operation["control_plane_sequence"]["job_start"]["actions"]
                    ),
                }
            )
        scenarios.extend(command_scenarios(name, operation, command_channels, extension_fields))
        scenarios.extend(recovery_scenarios(
            feature_plan, operation, name, reset_extended="reset_behavior" in extension_fields,
        ))
    return {
        "schema_version": 1,
        "source": "verifier_tool role-bound lifecycle stimulus generator",
        "feature_plan": feature_plan,
        "compiled_stimulus": compiled_stimulus,
        "reset": {
            "signal": str(reset.get("signal", "")),
            "active_value": active_value,
        },
        "scenarios": scenarios,
        "execution_contract": [
            "lifecycle scenarios are credited only from observed DUT events",
            "unknown command legality is blocking and is never guessed",
            "reset creates a new accounting epoch and explicitly aborts pending work",
        ],
    }
