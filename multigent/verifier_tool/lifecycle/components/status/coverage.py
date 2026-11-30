"""Observe busy samples and retirement edges."""

from __future__ import annotations

from ..._shared.coverage import read


def completion_bins(count: int) -> tuple[str, ...]:
    """Classify a newly observed completion edge by test-local count."""
    return ("observed", "back_to_back") if count >= 2 else ("observed",)


def error_signal_bins(value: int, previously_asserted: bool) -> tuple[str, ...]:
    if value:
        return ("asserted",)
    return ("inactive", "recovered") if previously_asserted else ("inactive",)


def sample_busy(snapshot, obligations, busy_state):
    hits = []
    for obligation_id, obligation in obligations.items():
        if obligation.get("template") != "busy_behavior":
            continue
        signal = str(obligation.get("bindings", {}).get("signal", ""))
        value = bool(read(snapshot, signal))
        previous = busy_state.get(signal)
        hits.append((obligation_id, "active" if value else "idle"))
        if previous and not value:
            hits.append((obligation_id, "retired"))
        busy_state[signal] = value
    return hits
