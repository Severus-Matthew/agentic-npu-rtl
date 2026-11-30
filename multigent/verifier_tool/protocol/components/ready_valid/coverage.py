"""Profile-independent handshake arrival coverage."""

from __future__ import annotations

from typing import Any, Mapping

from ....pool.role_pool.protocol_semantics import evaluate_protocol_expression
from ..._shared.sampling import read


def sample_handshake_order(
    state_store: dict[str, Any],
    obligation_id: str,
    snapshot: Mapping[str, Any],
    obligation: Mapping[str, Any],
) -> list[str]:
    bindings = obligation.get("bindings", {})
    event_bins = {
        str(item.get("event", "")): str(item.get("name", ""))
        for item in obligation.get("bins", [])
        if isinstance(item, Mapping)
    }
    required_events = {"simultaneous", "valid_before_ready", "ready_before_valid"}
    if not required_events <= set(event_bins):
        raise ValueError(
            f"{obligation_id} needs machine-readable arrival-order event bins"
        )
    valid_expression = bindings.get("valid_expression")
    ready_expression = bindings.get("ready_expression")
    valid = (
        evaluate_protocol_expression(valid_expression, snapshot)
        if isinstance(valid_expression, Mapping)
        else bool(read(snapshot, str(bindings["valid"])))
    )
    ready = (
        evaluate_protocol_expression(ready_expression, snapshot)
        if isinstance(ready_expression, Mapping)
        else bool(read(snapshot, str(bindings["ready"])))
    )
    key = f"arrival:{obligation_id}"
    previous = state_store.get(key)
    hits: list[str] = []
    if valid and ready:
        event = (
            "valid_before_ready"
            if previous == "valid"
            else "ready_before_valid"
            if previous == "ready"
            else "simultaneous"
        )
        hits.append(event_bins[event])
        state_store.pop(key, None)
    elif valid:
        state_store[key] = "valid"
    elif ready:
        state_store[key] = "ready"
    else:
        state_store.pop(key, None)
    return hits
