"""Executable assertion checkers for reset, jobs, busy, completion, and error."""

from __future__ import annotations

from typing import Any, Mapping, MutableMapping


from .._shared.snapshot import _fail, _read, _transfer
from ..components.command.assertion import check_accepted_commands
from ..components.reset.assertion import check_reset_outputs, is_lifecycle_reset_active
from ..components.retirement.assertion import check_retirement
from ..components.status.assertion import check_busy_status, check_status_cycle


def check_lifecycle_operations(
    snapshot: Mapping[str, Any],
    operations: list[Mapping[str, Any]],
    state: MutableMapping[str, Any],
    enabled_by_operation: Mapping[str, set[str]] | None = None,
    job_start_by_operation: Mapping[str, bool] | None = None,
    job_complete_by_operation: Mapping[str, bool] | None = None,
) -> None:
    """Check command, job, status, completion, and error assertions.

    `job_start_by_operation`/`job_complete_by_operation` carry this cycle's
    already-abstracted JOB_START/JOB_COMPLETE events for operations whose
    `job_acceptance`/`completion_style` is `control_plane_sequence` (see
    `components/control_plane_sequence/tracker.py`) -- everything below (busy tracking,
    completion-timing, reset-abort) only ever consumes the resulting
    `current["active"]` state, never how it was produced, exactly like it
    already never cared whether `_transfer()` came from a real ready/valid
    command or a smoke-driven one.
    """

    for operation in operations:
        name = str(operation["operation_name"])
        root = f"lifecycle.{name}"
        enabled_checkers = (
            set(enabled_by_operation.get(name, set()))
            if enabled_by_operation is not None
            else {
                "busy_tracks_active_job",
                "completion_matches_final_output",
                "illegal_command_errors_without_start",
                "response_error_follows_nonokay",
                "accepted_command_starts_job",
                "single_inflight_job_enforced",
                "no_output_without_active_job",
                "reset_aborts_pending_job",
                "status_pulses_are_one_cycle",
            }
        )
        # Preserve execution of already-generated TBs while giving the legacy
        # feature its precise implemented meaning: overlap rejection.
        if "legal_command_starts_one_job" in enabled_checkers:
            enabled_checkers.discard("legal_command_starts_one_job")
            enabled_checkers.add("single_inflight_job_enforced")

        def enabled(checker: str) -> bool:
            return checker in enabled_checkers

        current = state.setdefault("operations", {}).setdefault(name, {})
        for key, default in {
                "active": False,
                "completion_due": False,
                "previous_completion": 0,
                "previous_error": 0,
                "error_due": False,
                "error_due_sources": set(),
                "error_seen": False,
                "last_error_source": "",
                "start_pending": False,
                "retirement_count": 0,
                "outstanding_write_requests": 0,
                "final_output_retired": False,
                "reset_aborted_pending": name
                in set(state.get("_reset_aborted_operations", ())),
                "enabled_checkers": tuple(sorted(enabled_checkers)),
        }.items():
            current.setdefault(key, default)
        # The control-bus transaction tracker initializes this same state
        # entry before the generic lifecycle checker sees it.
        active_before = bool(current["active"])
        completion_name, error_name, completion, error = check_status_cycle(
            snapshot, operation, current, root=root, enabled=enabled,
        )

        job_start_fired = bool((job_start_by_operation or {}).get(name, False))
        job_complete_fired = bool((job_complete_by_operation or {}).get(name, False))
        command_tracking_enabled = bool(enabled_checkers & {
            "accepted_command_starts_job",
            "single_inflight_job_enforced",
            "illegal_command_errors_without_start",
            "no_output_without_active_job",
            "busy_tracks_active_job",
            "reset_aborts_pending_job",
        })
        accepted_legal = check_accepted_commands(
            snapshot, operation, current, root=root, active_before=active_before,
            error_name=error_name, enabled=enabled, command_tracking_enabled=command_tracking_enabled,
        )

        any_input = False
        for operation_input in operation.get("inputs", []):
            signals = operation_input.get("signals", {})
            if {"valid", "ready"} <= set(signals):
                any_input |= _transfer(snapshot, signals)

        any_output = False
        for output in operation.get("outputs", []):
            signals = output.get("signals", {})
            if not {"valid", "ready"} <= set(signals):
                continue
            transfer = _transfer(snapshot, signals)
            any_output |= transfer
        retirement_activity, final_transfer = check_retirement(
            snapshot, operation, current, root=root, enabled=enabled,
        )
        if (
            enabled("reset_aborts_pending_job")
            and current.get("reset_aborted_pending")
            and (any_output or final_transfer or completion or job_complete_fired)
        ):
            _fail(
                f"{root}.reset_aborts_pending_job",
                "work aborted by reset produced output or completion before a new legal job",
            )
        if enabled("no_output_without_active_job") and any_output and not active_before:
            _fail(f"{root}.no_output_without_active_job", "accepted output has no active legal job")
        busy = check_busy_status(snapshot, operation, root=root, enabled=enabled, active_before=active_before)
        if accepted_legal or job_start_fired:
            current["retirement_count"] = 0
            current["outstanding_write_requests"] = 0
            current["final_output_retired"] = False
            current["reset_aborted_pending"] = False
            remaining = set(state.get("_reset_aborted_operations", ()))
            remaining.discard(name)
            if remaining:
                state["_reset_aborted_operations"] = tuple(sorted(remaining))
            else:
                state.pop("_reset_aborted_operations", None)
        if accepted_legal and enabled("accepted_command_starts_job"):
            current["start_pending"] = True
        current["active"] = active_before or accepted_legal or job_start_fired
        for response in operation.get("error_responses", []):
            if not _transfer(snapshot, response):
                continue
            if _read(snapshot, str(response["resp"])) != 0:
                current["error_due"] |= bool(error_name) and enabled("response_error_follows_nonokay")
                current["error_due_sources"].add("response")
                current["active"] = False
        if final_transfer:
            current["final_output_retired"] = True
        uses_control_plane = isinstance(operation.get("control_plane_sequence"), Mapping)
        if (
            job_complete_fired
            and uses_control_plane
            and operation.get("retirements")
            and enabled("completion_matches_final_output")
            and not current["final_output_retired"]
        ):
            _fail(
                f"{root}.completion_matches_final_output",
                "control-plane completion was observed before final output retirement"
                f" (retirement_count={current['retirement_count']}, "
                f"outstanding_write_requests={current['outstanding_write_requests']})",
            )
        if (final_transfer and not uses_control_plane) or job_complete_fired:
            current["active"] = False
            current["completion_due"] = bool(completion_name) and enabled("completion_matches_final_output")
        if current.get("start_pending") and (
            busy
            or any_input
            or any_output
            or retirement_activity
            or final_transfer
            or completion
            or job_complete_fired
        ):
            current["start_pending"] = False
        current["previous_completion"] = int(bool(completion))
        current["previous_error"] = int(bool(error))


def finalize_lifecycle_checker_state(
    plan: Mapping[str, Any], state: MutableMapping[str, Any]
) -> None:
    pending = []
    for name, current in state.get("operations", {}).items():
        enabled = set(current.get("enabled_checkers", ()))
        if current.get("start_pending") and "accepted_command_starts_job" in enabled:
            _fail(
                f"lifecycle.{name}.accepted_command_starts_job",
                "an accepted legal command produced no observable job progress",
            )
        if current.get("active") and enabled & {
            "accepted_command_starts_job", "single_inflight_job_enforced",
            "no_output_without_active_job",
            "busy_tracks_active_job", "completion_matches_final_output",
            "reset_aborts_pending_job",
        }:
            pending.append(f"{name}:active_job")
        if current.get("completion_due"):
            pending.append(f"{name}:completion_due")
        if current.get("error_due"):
            pending.append(f"{name}:error_due")
    if pending:
        raise AssertionError(
            "feature=runtime.lifecycle_finalization; finite test ended with " + ", ".join(pending)
        )


__all__ = [
    "check_lifecycle_operations",
    "check_reset_outputs",
    "finalize_lifecycle_checker_state",
    "is_lifecycle_reset_active",
]
