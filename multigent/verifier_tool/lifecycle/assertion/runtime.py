"""Runtime orchestration for code-owned lifecycle assertion checkers."""

from __future__ import annotations

from typing import Any, Mapping, MutableMapping

from multigent.verifier_tool.feature_plan import build_lifecycle_feature_plan
from multigent.verifier_tool.pool.feature_plans.compiler import (
    compile_assertion_feature_plan,
)

from .assertion_checkers import (
    check_lifecycle_operations,
    finalize_lifecycle_checker_state,
)
from ..components.control_plane_sequence.tracker import advance_control_plane_sequence
from ..components.reset.assertion import apply_reset_sample


def build_lifecycle_assertion_plan(
    interface_plan: Mapping[str, Any], operation_metadata: Mapping[str, Any]
) -> dict[str, Any]:
    """Build the inert lifecycle assertion plan embedded in a generated TB."""

    feature_plan = build_lifecycle_feature_plan(interface_plan, operation_metadata)
    compiled_assertions = compile_assertion_feature_plan(feature_plan)
    bindings = feature_plan["bindings"]
    enabled_by_operation: dict[str, list[str]] = {}
    for item in compiled_assertions["entries"]:
        operation_name = str(item.get("scope_name", ""))
        if item.get("scope") != "operation" or not operation_name:
            continue
        enabled_by_operation.setdefault(operation_name, []).append(
            str(item["implementation"])
        )
    return {
        "schema_version": 2,
        "feature_plan": feature_plan,
        "compiled_assertions": compiled_assertions,
        "reset": dict(bindings.get("reset", {})),
        "reset_outputs": dict(bindings.get("reset_outputs", {})),
        "operations": list(bindings.get("operations", [])),
        "enabled_by_operation": {
            name: tuple(sorted(set(checkers)))
            for name, checkers in enabled_by_operation.items()
        },
        "features": tuple(
            str(item["id"]) for item in compiled_assertions["entries"]
        ),
    }


def check_lifecycle_assertions(
    snapshot: Mapping[str, Any],
    plan: Mapping[str, Any],
    state: MutableMapping[str, Any],
) -> None:
    """Run the selected lifecycle assertion checkers for one sampled cycle."""

    if apply_reset_sample(snapshot, plan, state):
        return

    state.pop("_reset_active_samples", None)
    operations = list(plan.get("operations", []))
    job_start_by_operation: dict[str, bool] = {}
    job_complete_by_operation: dict[str, bool] = {}
    for operation in operations:
        sequence = operation.get("control_plane_sequence")
        if not isinstance(sequence, Mapping):
            continue
        name = str(operation.get("operation_name", ""))
        control_signals = operation["control_plane_signals"]
        sub_state = state.setdefault("operations", {}).setdefault(name, {})
        started, completed = advance_control_plane_sequence(snapshot, control_signals, sequence, sub_state)
        job_start_by_operation[name] = started
        job_complete_by_operation[name] = completed
    check_lifecycle_operations(
        snapshot,
        operations,
        state,
        {
            str(name): set(map(str, checkers))
            for name, checkers in plan.get("enabled_by_operation", {}).items()
        },
        job_start_by_operation,
        job_complete_by_operation,
    )


def finalize_lifecycle_assertions(
    plan: Mapping[str, Any], state: MutableMapping[str, Any]
) -> None:
    """Finalize temporal lifecycle checker state at the end of a finite test."""

    finalize_lifecycle_checker_state(plan, state)


__all__ = [
    "build_lifecycle_assertion_plan",
    "check_lifecycle_assertions",
    "finalize_lifecycle_assertions",
]
