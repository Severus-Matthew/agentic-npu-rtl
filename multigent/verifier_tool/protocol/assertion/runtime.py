"""Runtime orchestration for code-owned protocol assertion checkers."""

from __future__ import annotations

from typing import Any, Mapping, MutableMapping

from multigent.verifier_tool.feature_plan import build_protocol_feature_plan
from multigent.verifier_tool.pool.feature_plans.compiler import (
    compile_assertion_feature_plan,
)

from .assertion_checkers import (
    check_axi4,
    check_axi4_lite,
    check_axi4_stream,
    check_event_correlations,
    check_stall_stability,
    check_transaction_accounting,
    check_standard_signal_widths,
    check_valid_low_during_reset,
    finalize_protocol_checker_state,
)


def build_protocol_assertion_plan(interface_plan: Mapping[str, Any]) -> dict[str, Any]:
    """Build the inert protocol assertion plan embedded in a generated TB."""

    feature_plan = build_protocol_feature_plan(interface_plan)
    compiled_assertions = compile_assertion_feature_plan(feature_plan)
    stalls = [
        {
            "id": str(item["id"]),
            "valid": str(item.get("bindings", {}).get("valid", "")),
            "ready": str(item.get("bindings", {}).get("ready", "")),
            **{
                key: item.get("bindings", {})[key]
                for key in (
                    "valid_expression",
                    "ready_expression",
                    "stalled_expression",
                    "abort_expression",
                )
                if item.get("bindings", {}).get(key) is not None
            },
            "content": tuple(
                map(str, item.get("bindings", {}).get("content", ()))
            ),
        }
        for item in compiled_assertions["entries"]
        if item.get("implementation") == "stall_stability"
    ]
    transaction_accounting = [
        {"id": str(item["id"]), **dict(item.get("bindings", {}))}
        for item in compiled_assertions["entries"]
        if item.get("implementation") == "transaction_accounting"
    ]
    event_correlations = [
        {
            "feature_id": str(item["id"]),
            **dict(item.get("bindings", {})),
        }
        for item in compiled_assertions["entries"]
        if item.get("implementation") == "event_correlation"
    ]
    reset_binding = feature_plan.get("bindings", {}).get("reset", {})
    reset = str(reset_binding.get("signal", ""))
    candidate = reset_binding.get("active_value")
    active_value: int | None = int(candidate) if candidate in {0, 1} else None
    standard_groups = list(
        feature_plan.get("bindings", {}).get("standard_groups", [])
    )
    valid_reset_features: dict[str, str] = {}
    valid_reset_settle_cycles: dict[str, int] = {}
    for item in compiled_assertions["entries"]:
        if item.get("implementation") != "valid_low_during_reset":
            continue
        for signal in item.get("bindings", {}).get("valid_signals", ()):
            valid_reset_features[str(signal)] = str(item["id"])
            valid_reset_settle_cycles[str(signal)] = int(
                item.get("bindings", {}).get(
                    "settle_cycles", reset_binding.get("settle_cycles", 0)
                )
            )
    valid_signals = tuple(sorted(valid_reset_features))
    features = [str(item["id"]) for item in compiled_assertions["entries"]]
    return {
        "schema_version": 2,
        "feature_plan": feature_plan,
        "compiled_assertions": compiled_assertions,
        "reset": reset,
        "reset_active_value": active_value,
        "reset_settle_cycles": int(reset_binding.get("settle_cycles", 0)),
        "valid_signals": valid_signals,
        "valid_reset_features": valid_reset_features,
        "valid_reset_settle_cycles": valid_reset_settle_cycles,
        "stalls": stalls,
        "transaction_accounting": transaction_accounting,
        "event_correlations": event_correlations,
        "standard_groups": standard_groups,
        "features": tuple(dict.fromkeys(features)),
    }


def check_protocol_assertions(
    snapshot: Mapping[str, Any],
    plan: Mapping[str, Any],
    state: MutableMapping[str, Any],
    *,
    reset_active_edge: bool = False,
) -> dict[str, int]:
    """Run the selected protocol assertion checkers for one sampled cycle."""

    reset = str(plan.get("reset", ""))
    active = plan.get("reset_active_value")
    reset_active = bool(
        reset
        and active in {0, 1}
        and reset in snapshot
        and int(bool(snapshot[reset])) == int(active)
    )
    if reset_active:
        # Synchronous DUT-driven outputs are due after the active edge.
        # Keep the pre-edge sampling schedule for testbench-driven inputs.
        edge_valids = plan.get("reset_edge_valid_signals", ())
        has_valid_sample = any(
            signal in snapshot for signal in plan.get("valid_signals", ())
        )
        active_samples = int(state.get("_reset_active_samples", 0)) + int(
            has_valid_sample and not reset_active_edge
        )
        active_edges = int(state.get("_reset_active_edges", 0)) + int(reset_active_edge)
        state.clear()
        state["_reset_active_samples"] = active_samples
        if edge_valids:
            state["_reset_active_edges"] = active_edges
        elapsed = active_edges if reset_active_edge else active_samples
        eligible_valids = tuple(
            str(signal)
            for signal in plan.get("valid_signals", ())
            if (signal in edge_valids) == reset_active_edge
            and elapsed > int(
                plan.get("valid_reset_settle_cycles", {}).get(
                    signal, plan.get("reset_settle_cycles", 0)
                )
            )
        )
        if has_valid_sample and eligible_valids:
            check_valid_low_during_reset(
                snapshot,
                reset,
                eligible_valids,
                plan.get("valid_reset_features", {}),
            )
        return {}

    state.pop("_reset_active_samples", None)
    state.pop("_reset_active_edges", None)
    if plan.get("event_correlations"):
        state["_protocol_cycle"] = int(state.get("_protocol_cycle", -1)) + 1

    completed = check_stall_stability(snapshot, plan, state)
    check_transaction_accounting(snapshot, plan, state)
    if plan.get("event_correlations"):
        check_event_correlations(snapshot, plan, state)
    group_states = state.setdefault("groups", {})
    for group in plan.get("standard_groups", []):
        group_state = group_states.setdefault(str(group["name"]), {})
        check_standard_signal_widths(snapshot, group, group_state)
        profile = str(group["profile"])
        if profile == "axi4":
            check_axi4(snapshot, group, group_state)
        elif profile == "axi4_lite":
            check_axi4_lite(snapshot, group, group_state)
        elif profile == "axi4_stream":
            check_axi4_stream(snapshot, group, group_state)
    if not state.get("stalls"):
        state.pop("stalls", None)
    if not state.get("groups"):
        state.pop("groups", None)
    if not state.get("transaction_accounting"):
        state.pop("transaction_accounting", None)
    return completed


def finalize_protocol_assertions(
    plan: Mapping[str, Any], state: MutableMapping[str, Any]
) -> None:
    """Finalize temporal protocol checker state at the end of a finite test."""

    finalize_protocol_checker_state(plan, state)


__all__ = [
    "build_protocol_assertion_plan",
    "check_protocol_assertions",
    "finalize_protocol_assertions",
]
