"""Check busy, completion, and error against observed job events."""

from __future__ import annotations

from ..._shared.snapshot import _fail, _read, _status_signal


def check_status_cycle(snapshot, operation, current, *, root, enabled):
    """Validate bound completion and error signals against the preceding cycle."""
    status = operation.get("status", {})
    completion_name = _status_signal(status, "completion")
    error_name = _status_signal(status, "error")
    completion = _read(snapshot, completion_name) if completion_name else 0
    error = _read(snapshot, error_name) if error_name else 0
    raw_error_style = operation["policy"]["error_style"]
    error_style = raw_error_style if isinstance(raw_error_style, str) else "verifier_extension"
    raw_completion_style = operation["policy"]["completion_style"]
    completion_style = (
        raw_completion_style
        if isinstance(raw_completion_style, str)
        else "verifier_extension"
    )
    if (
        enabled("status_pulses_are_one_cycle")
        and completion_style == "pulse"
        and completion
        and current["previous_completion"]
    ):
        _fail(f"{root}.status_pulses_are_one_cycle", "completion remained high for multiple samples")
    if enabled("status_pulses_are_one_cycle") and error_style == "pulse" and error and current["previous_error"]:
        _fail(f"{root}.status_pulses_are_one_cycle", "error remained high for multiple samples")
    if enabled("completion_matches_final_output") and current["completion_due"] and not completion:
        _fail(
            f"{root}.completion_matches_final_output",
            "final output was not followed by completion"
            f" (retirement_count={current['retirement_count']}, "
            f"outstanding_write_requests={current['outstanding_write_requests']})",
        )
    if enabled("completion_matches_final_output") and completion and not current["completion_due"]:
        _fail(f"{root}.completion_matches_final_output", "completion occurred without a preceding final output transfer")
    current["completion_due"] = False
    due_sources = set(current.get("error_due_sources", ()))
    if current["error_due"] and not error:
        if "response" in due_sources and enabled("response_error_follows_nonokay"):
            _fail(f"{root}.response_error_follows_nonokay", "non-OKAY response was not followed by error")
        if "illegal" in due_sources and enabled("illegal_command_errors_without_start"):
            _fail(f"{root}.illegal_command_errors_without_start", "illegal command was not followed by error")
    if (enabled("illegal_command_errors_without_start") or enabled("response_error_follows_nonokay")) and error and not due_sources and not (
        error_style == "sticky_until_reset" and current.get("error_seen")
    ):
        feature = (
            "illegal_command_errors_without_start"
            if enabled("illegal_command_errors_without_start")
            else "response_error_follows_nonokay"
        )
        _fail(f"{root}.{feature}", "error occurred without an accepted illegal command or non-OKAY response")
    if (
        (enabled("illegal_command_errors_without_start") or enabled("response_error_follows_nonokay"))
        and
        error_style == "sticky_until_reset"
        and current.get("error_seen")
        and not error
    ):
        feature = (
            "response_error_follows_nonokay"
            if current.get("last_error_source") == "response"
            else "illegal_command_errors_without_start"
        )
        _fail(
            f"{root}.{feature}",
            "sticky error deasserted without reset",
        )
    if error:
        current["error_seen"] = True
        if due_sources:
            current["last_error_source"] = (
                "response" if "response" in due_sources else "illegal"
            )
    current["error_due"] = False
    current["error_due_sources"] = set()

    return completion_name, error_name, completion, error


def check_busy_status(snapshot, operation, *, root, enabled, active_before):
    """Check the busy signal against the lifecycle state entering this cycle."""
    busy_name = _status_signal(operation.get("status", {}), "busy")
    busy = bool(_read(snapshot, busy_name)) if busy_name else False
    if busy_name and enabled("busy_tracks_active_job"):
        if active_before and not busy:
            _fail(f"{root}.busy_tracks_active_job", "busy is low while a legal job is active")
        if not active_before and busy:
            _fail(f"{root}.busy_tracks_active_job", "busy is high without an active legal job")
    return busy
