"""Lifecycle rules for legal, illegal and overlapping accepted commands."""

from collections.abc import Callable, MutableMapping
from typing import Any, Mapping

from ..._shared.snapshot import _fail, _read, _transfer
from .legality import CommandLegalityError, evaluate_command


def check_accepted_commands(
    snapshot: Mapping[str, Any], operation: Mapping[str, Any],
    current: MutableMapping[str, Any], *, root: str, active_before: bool,
    error_name: str, enabled: Callable[[str], bool], command_tracking_enabled: bool,
) -> bool:
    accepted_legal = False
    for command in operation.get("commands", []) if command_tracking_enabled else ():
        signals = command.get("signals", {})
        if not _transfer(snapshot, signals):
            continue
        value = _read(snapshot, str(signals["payload"]))
        try:
            decision = evaluate_command(command, value, snapshot)
        except CommandLegalityError as exc:
            raise AssertionError(f"feature={root}.command_legality; {exc}") from exc
        if decision.opcode_allowed is None:
            if enabled("accepted_command_starts_job") or enabled("single_inflight_job_enforced"):
                _fail(f"{root}.accepted_command_starts_job", "command legal values are unresolved")
            continue
        if decision.may_start_job:
            if active_before and enabled("single_inflight_job_enforced"):
                _fail(
                    f"{root}.single_inflight_job_enforced",
                    "a second legal command was accepted while a job was active",
                )
            else:
                accepted_legal = True
        else:
            if active_before and enabled("illegal_command_errors_without_start"):
                _fail(f"{root}.illegal_command_errors_without_start", "illegal command was accepted while a job was active")
            current["error_due"] |= bool(error_name) and enabled("illegal_command_errors_without_start")
            current["error_due_sources"].add("illegal")
    return accepted_legal
