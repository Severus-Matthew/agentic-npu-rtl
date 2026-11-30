"""Observed-event coverage for command, job, reset-abort, and recovery lifecycle."""

from __future__ import annotations

from typing import Any, Mapping

from .._shared.coverage import expected_transfers, read, transfer
from ..components.command.coverage import sample_command_acceptance
from ..components.control_plane_sequence.tracker import advance_control_plane_sequence
from ..components.reset.coverage import record_recovery_coverage, sample_reset_abort
from ..components.retirement.coverage import sample_retirement
from ..components.status.coverage import sample_busy


def _record_job_start(current, hits, job_id):
    current["active"] = True
    current["counts"] = {}
    current["progress_observed"] = False
    if current.get("awaiting_clean_recovery"):
        current["recovery_job_started"] = True
    if job_id:
        hits.append((job_id, "accepted"))


class LifecycleCoverageMonitor:
    """Classify lifecycle events without trusting stimulus labels."""

    def __init__(self, plan: Mapping[str, Any]) -> None:
        self.obligations = {
            str(item["id"]): dict(item)
            for item in plan.get("obligations", [])
            if item.get("template")
            in {"busy_behavior", "command_legality", "job_lifecycle", "reset_abort_phase", "post_reset_purity"}
        }
        resolved_operations = (
            plan.get("lifecycle_plan", {})
            .get("feature_plan", {})
            .get("bindings", {})
            .get("operations", [])
        )
        if not resolved_operations:
            resolved_operations = plan.get("operation_metadata", {}).get(
                "operations", []
            )
        self.operation_metadata = {
            str(item.get("operation_name", "")): dict(item)
            for item in resolved_operations
            if isinstance(item, Mapping)
        }
        self.state: dict[str, Any] = {}

    def reset(self) -> None:
        self.state.clear()

    def _obligation(self, template: str, operation_name: str | None = None) -> str | None:
        matches = [
            identity
            for identity, item in self.obligations.items()
            if item.get("template") == template
            and (
                operation_name is None
                or item.get("bindings", {}).get("operation_name") == operation_name
            )
        ]
        return matches[0] if len(matches) == 1 else None

    def sample(
        self, snapshot: Mapping[str, Any], *, reset_active: bool
    ) -> list[tuple[str, str]]:
        hits: list[tuple[str, str]] = []
        if reset_active:
            return sample_reset_abort(
                self.state.get("operations", {}), self.operation_metadata, self._obligation,
            )

        hits.extend(sample_busy(snapshot, self.obligations, self.state.setdefault("busy", {})))

        operation_states = self.state.setdefault("operations", {})
        for name, operation in self.operation_metadata.items():
            current = operation_states.setdefault(
                name,
                {
                    "active": False,
                    "counts": {},
                    "awaiting_clean_recovery": False,
                    "control_plane_tracker": {},
                },
            )
            lifecycle = operation.get("lifecycle", {})
            job_id = self._obligation("job_lifecycle", name)
            control_start = False
            control_complete = False
            sequence = operation.get("control_plane_sequence")
            control_signals = operation.get("control_plane_signals")
            if isinstance(sequence, Mapping) and isinstance(control_signals, Mapping):
                try:
                    control_start, control_complete = advance_control_plane_sequence(
                        snapshot,
                        control_signals,
                        sequence,
                        current.setdefault("control_plane_tracker", {}),
                    )
                except AssertionError as exc:
                    raise ValueError(str(exc)) from exc
            if control_start:
                _record_job_start(current, hits, job_id)
            policy = operation.get("policy", lifecycle.get("policy", {}))
            for decision, command_hits in sample_command_acceptance(
                snapshot, lifecycle.get("job_accept_channels", []), self.obligations,
            ):
                hits.extend(command_hits)
                overlap = current["active"] and policy.get("job_overlap") == "single_inflight"
                if decision.may_start_job and not overlap:
                    _record_job_start(current, hits, job_id)
            tracking_job = current["active"]
            input_progress = False
            seen_input_channels: set[str] = set()
            for binding in operation.get("inputs", []):
                channel = str(binding.get("channel", ""))
                if channel in seen_input_channels:
                    continue
                seen_input_channels.add(channel)
                signals = binding.get("signals", {})
                if not {"valid", "ready"} <= set(signals) or not transfer(snapshot, signals):
                    continue
                input_progress = True
                candidates = [
                    item
                    for item in operation.get("inputs", [])
                    if str(item.get("channel", "")) == channel
                    and int(current["counts"].get(str(item.get("data_object", "")), 0))
                    < expected_transfers(item, operation.get("dimensions", {}))
                ]
                if candidates:
                    object_name = str(candidates[0].get("data_object", ""))
                    current["counts"][object_name] = int(
                        current["counts"].get(object_name, 0)
                    ) + 1
            retired_hits, output_progress = sample_retirement(
                snapshot, operation, current, control_complete=control_complete, job_id=job_id,
            )
            if job_id and tracking_job and not current.get("progress_observed"):
                busy = lifecycle.get("status_bindings", {}).get("busy", ())
                progress = (
                    any(read(snapshot, str(signal)) for signal in busy)
                    if busy else control_start or input_progress or output_progress
                )
                if progress:
                    current["progress_observed"] = True
                    hits.append((job_id, "active"))
            hits.extend(retired_hits)
        return hits

    def record_checked_job(self, operation_name: str) -> list[tuple[str, str]]:
        name = str(operation_name)
        current = self.state.get("operations", {}).get(name)
        return record_recovery_coverage(current, self._obligation("post_reset_purity", name))


__all__ = ["LifecycleCoverageMonitor"]
