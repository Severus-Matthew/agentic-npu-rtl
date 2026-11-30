"""Plan idle reset, abort phases, and recovery jobs."""

from __future__ import annotations

from typing import Any, Mapping

from ....pool.feature_plans.common import safe_id


def _reset_abort_bins(feature_plan: Mapping[str, Any], operation_name: str) -> set[str]:
    obligation_id = f"operation.{safe_id(operation_name)}.reset_abort_phase"
    matches = [
        item
        for item in feature_plan.get("coverage_obligations", [])
        if str(item.get("id", "")) == obligation_id
    ]
    if len(matches) != 1:
        return set()
    return {
        str(item.get("name", ""))
        for item in matches[0].get("bins", [])
        if item.get("required", True)
    }


def idle_reset_scenario(reset: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": "lifecycle.reset.idle",
        "kind": "reset_idle",
        "phase": "idle",
        "reset": str(reset.get("signal", "")),
        "active_value": reset.get("active_value"),
        "coverage_targets": [f"signal.{safe_id(reset.get('signal', ''))}.reset_behavior"],
    }


def recovery_scenarios(feature_plan, operation, name, *, reset_extended):
    """Plan resets only for phases with required coverage bins."""
    scenarios = []
    required_abort_bins = _reset_abort_bins(feature_plan, name)
    phases = [
        {"phase": "idle", "progress": 0},
        *[
            {
                "phase": f"input_{safe_id(item.get('data_object'))}",
                "data_object": str(item.get("data_object", "")),
                "progress": "after_at_least_one_accepted_element",
            }
            for item in operation.get("inputs", [])
            if isinstance(item, Mapping)
        ],
        {"phase": "compute", "progress": "all_inputs_accepted_before_first_output"},
        {"phase": "output", "progress": "after_at_least_one_accepted_output"},
    ]
    phases = [item for item in phases if item["phase"] in required_abort_bins]
    for phase in phases if not reset_extended else ():
        scenarios.append(
            {
                "id": f"lifecycle.{name}.reset.{phase['phase']}",
                "kind": "reset_abort",
                "operation_name": name,
                **phase,
                "requirements": [
                    "no completion is attributable to reset-aborted work",
                    "no accepted pre-reset transfer is associated with a post-reset job",
                ],
            }
        )
    if not reset_extended:
        scenarios.append(
            {
                "id": f"lifecycle.{name}.post_reset_purity",
                "kind": "abort_then_clean_job",
                "operation_name": name,
                "requirements": [
                    "new job uses only post-reset accepted inputs",
                    "new job matches the code-owned golden model",
                    "aborted work produces no ghost output or completion",
                ],
            }
        )
    return scenarios
