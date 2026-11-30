"""Observe result transfers and lifecycle completion."""

from __future__ import annotations

from ..._shared.coverage import read, transfer


def sample_retirement(snapshot, operation, current, *, control_complete, job_id):
    """Return retirement hits and whether a result transfer or completion was seen."""
    hits = []
    progress = False
    lifecycle = operation.get("lifecycle", {})
    seen_output_channels: set[str] = set()
    for binding in operation.get("outputs", []):
        channel = str(binding.get("channel", ""))
        if channel in seen_output_channels:
            continue
        seen_output_channels.add(channel)
        signals = binding.get("signals", {})
        if not {"valid", "ready"} <= set(signals) or not transfer(snapshot, signals):
            continue
        progress = True
        object_name = str(binding.get("data_object", ""))
        current["counts"][object_name] = int(
            current["counts"].get(object_name, 0)
        ) + 1
        if current.get("awaiting_clean_recovery") and not current.get("active"):
            current["ghost_output"] = True
    completion_names = tuple(map(str, lifecycle.get("status_bindings", {}).get("completion", ())))
    if control_complete or any(
        bool(read(snapshot, signal)) for signal in completion_names
    ):
        progress = True
        if current.get("awaiting_clean_recovery") and not current.get("recovery_job_started"):
            current["ghost_completion"] = True
        if current.get("active"):
            current["active"] = False
            if job_id:
                hits.append((job_id, "retired"))
    return hits, progress
