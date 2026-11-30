"""Sample reset-abort phase and checked recovery evidence."""

from __future__ import annotations

from typing import Any, Mapping

from ..._shared.coverage import expected_transfers


def reset_signal_bins(value: int, active_value: int, previous: int | None) -> tuple[str, ...]:
    if value == active_value:
        return ("asserted",)
    if previous == active_value:
        return ("deasserted", "release")
    return ("deasserted",)


def _phase(operation: Mapping[str, Any], current: Mapping[str, Any]) -> str:
    counts = current.get("counts", {})
    dimensions = operation.get("dimensions", {})
    for binding in operation.get("inputs", []):
        object_name = str(binding.get("data_object", ""))
        if int(counts.get(object_name, 0)) < expected_transfers(binding, dimensions):
            return f"input_{str(binding.get('data_object', '')).lower()}"
    if any(
        int(counts.get(str(item.get("data_object", "")), 0))
        for item in operation.get("outputs", [])
    ):
        return "output"
    return "compute"


def sample_reset_abort(operation_states, operations, find_obligation):
    """Reset the coverage epoch and report only observed aborts."""
    hits = []
    for name, current in operation_states.items():
        abort_id = find_obligation("reset_abort_phase", name)
        job_id = find_obligation("job_lifecycle", name)
        if abort_id:
            hits.append((abort_id, _phase(operations[name], current) if current.get("active") else "idle"))
        if job_id and current.get("active"):
            hits.append((job_id, "aborted"))
        if current.get("active"):
            current["awaiting_clean_recovery"] = True
            current["ghost_output"] = False
            current["ghost_completion"] = False
            current["recovery_job_started"] = False
        current["active"] = False
        current["counts"] = {}
        current["control_plane_tracker"] = {}
    return hits



def record_recovery_coverage(current, obligation_id):
    """Sample accepted recovery after replay through the golden checker."""
    if not current or not obligation_id or not current.get("awaiting_clean_recovery"):
        return []
    hits = [(obligation_id, "clean_recovery_job")]
    if not current.get("ghost_output"):
        hits.append((obligation_id, "no_ghost_output"))
    if not current.get("ghost_completion"):
        hits.append((obligation_id, "no_ghost_completion"))
    current["awaiting_clean_recovery"] = False
    current["recovery_job_started"] = False
    return hits
