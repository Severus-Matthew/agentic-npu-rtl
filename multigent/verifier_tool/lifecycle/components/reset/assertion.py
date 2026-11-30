"""Lifecycle assertions for explicit reset bindings and output values."""

from typing import Any, Mapping, MutableMapping

from ....pool.lifecycle_policy_pool import policy_extension_request
from ..._shared.snapshot import _fail, _read


def is_lifecycle_reset_active(
    snapshot: Mapping[str, Any], reset: Mapping[str, Any]
) -> bool:
    """Return whether the bound lifecycle reset is active in this snapshot."""

    reset_name = str(reset.get("signal", ""))
    active_value = reset.get("active_value")
    return bool(
        reset_name
        and active_value in {0, 1}
        and int(bool(_read(snapshot, reset_name))) == int(active_value)
    )


def check_reset_outputs(
    snapshot: Mapping[str, Any], reset_outputs: Mapping[str, Any]
) -> None:
    """Check the contract-declared output values while reset is active."""

    for signal, expected in reset_outputs.items():
        if signal not in snapshot:
            continue
        observed = _read(snapshot, str(signal))
        if observed != int(expected):
            _fail(
                "lifecycle.reset.outputs_match_declared_reset_values",
                f"signal={signal} expected={expected} observed={observed}",
            )


def apply_reset_sample(
    snapshot: Mapping[str, Any], plan: Mapping[str, Any], state: MutableMapping[str, Any],
) -> bool:
    """Apply reset assertions and preserve only explicitly retained job state."""
    if is_lifecycle_reset_active(snapshot, plan.get("reset", {})):
        # Reset-only rising-edge snapshots clear temporal state but do not
        # represent another sampled DUT output cycle.
        has_output_sample = any(
            signal in snapshot for signal in plan.get("reset_outputs", {})
        )
        active_samples = int(state.get("_reset_active_samples", 0)) + int(has_output_sample)
        state["_reset_active_samples"] = active_samples
        if has_output_sample and active_samples > int(plan.get("reset", {}).get("settle_cycles", 0)):
            check_reset_outputs(snapshot, plan.get("reset_outputs", {}))
        # Built-in ``abort_inflight`` owns the normal state-clear transition.
        # A contract-local reset_behavior extension must not silently inherit
        # that assumption: preserve its per-operation job state so the exact
        # extension checker remains the only authority on in-flight work.
        # Status pulse history is a separate, built-in reset boundary and is
        # restarted so samples on opposite sides of reset are not treated as
        # consecutive pulse cycles.
        operation_state = state.get("operations", {})
        preserved: dict[str, dict[str, Any]] = {}
        aborted_operations: set[str] = set()
        if isinstance(operation_state, Mapping):
            for operation in plan.get("operations", []):
                if not isinstance(operation, Mapping):
                    continue
                name = str(operation.get("operation_name", ""))
                current = operation_state.get(name)
                enabled = set(plan.get("enabled_by_operation", {}).get(name, ()))
                if (
                    name
                    and isinstance(current, Mapping)
                    and current.get("active")
                    and "reset_aborts_pending_job" in enabled
                    and operation.get("policy", {}).get("reset_behavior")
                    == "abort_inflight"
                ):
                    aborted_operations.add(name)
                reset_behavior = operation.get("policy", {}).get("reset_behavior")
                if policy_extension_request(reset_behavior) is None:
                    continue
                if not name or not isinstance(current, Mapping):
                    continue
                preserved[name] = dict(current)
                preserved[name]["previous_completion"] = 0
                preserved[name]["previous_error"] = 0
                preserved[name]["error_seen"] = False
        state.clear()
        state["_reset_active_samples"] = active_samples
        state["reset_seen"] = True
        if aborted_operations:
            state["_reset_aborted_operations"] = tuple(sorted(aborted_operations))
        if preserved:
            state["operations"] = preserved
        return True
    return False
