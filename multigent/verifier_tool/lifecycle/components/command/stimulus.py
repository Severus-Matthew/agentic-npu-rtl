"""Plan legal, illegal, and recovery command cases from frozen bindings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .legality import CommandLegalityError, evaluate_command


@dataclass(frozen=True)
class IllegalCommandCase:
    opcode: int
    metadata_values: dict[str, int]
    misaligned_field: str | None = None


def illegal_command_cases(
    command: Mapping[str, Any], legal_metadata: Mapping[str, int] | None = None,
) -> list[IllegalCommandCase]:
    """Generate witnesses for each declared way a command can be rejected."""
    legal_values = command.get("legal_values", ())
    if not legal_values:
        return []
    opcode = int(legal_values[0])
    metadata = {str(field["signal"]): 0 for field in command.get("metadata_fields", ())}
    metadata.update(legal_metadata or {})
    if not evaluate_command(command, opcode, metadata).may_start_job:
        raise CommandLegalityError("Illegal-command cases need a legal baseline command")

    cases = []
    illegal_value = command.get("illegal_value")
    if illegal_value is not None and evaluate_command(command, int(illegal_value), metadata).opcode_allowed is False:
        cases.append(IllegalCommandCase(int(illegal_value), dict(metadata)))
    for field in command.get("metadata_fields", ()):
        signal = str(field["signal"])
        # Flipping the least significant bit stays within the bound wire width.
        candidate = {**metadata, signal: metadata[signal] ^ 1}
        if evaluate_command(command, opcode, candidate).misaligned_fields == (signal,):
            cases.append(IllegalCommandCase(opcode, candidate, signal))
    return cases


def command_scenarios(name, operation, command_channels, extension_fields):
    """Resolve declared legal encodings and handling of illegal commands."""
    scenarios = []
    command = dict(command_channels[0]) if command_channels else {}
    legal_values = list(map(int, command.get("legal_values", [])))
    if command_channels and not legal_values:
        scenarios.append(
            {
                "id": f"lifecycle.{name}.command.legality_unresolved",
                "kind": "metadata_blocker",
                "reason": "command legal values are not machine-readable",
            }
        )
    elif command_channels:
        scenarios.append(
            {
                "id": f"lifecycle.{name}.command.legal",
                "kind": "legal_command",
                "operation_name": name,
                "command": command,
                "value": legal_values[0],
            }
        )
        if not extension_fields & {
            "illegal_command_behavior", "error_style", "error_timing",
        }:
            for case in illegal_command_cases(command):
                field = case.misaligned_field
                suffix = f"misaligned_{field}" if field else "illegal"
                scenarios.append({
                    "id": f"lifecycle.{name}.command.{suffix}",
                    "kind": "illegal_command",
                    "operation_name": name,
                    "command": command,
                    "value": case.opcode,
                    **({"metadata_values": case.metadata_values} if field else {}),
                })
                recovery_suffix = f"{suffix}_then_legal"
                scenarios.append({
                    "id": f"lifecycle.{name}.command.{recovery_suffix}",
                    "kind": "illegal_then_legal_recovery",
                    "operation_name": name,
                    "command": command,
                    "illegal_value": case.opcode,
                    "legal_value": legal_values[0],
                    **({"illegal_metadata_values": case.metadata_values} if field else {}),
                    "clear_error_before_legal_job": (
                        "reset"
                        if operation["policy"]["error_style"] == "sticky_until_reset"
                        else "pulse_deassertion"
                    ),
                })
    return scenarios
