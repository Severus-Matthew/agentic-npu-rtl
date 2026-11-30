"""Evaluate the declared contents of a command after transport acceptance."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


class CommandLegalityError(ValueError):
    """A declared legality rule cannot be evaluated from the available fields."""


@dataclass(frozen=True)
class CommandDecision:
    opcode_allowed: bool | None
    misaligned_fields: tuple[str, ...] = ()

    @property
    def may_start_job(self) -> bool:
        return self.opcode_allowed is True and not self.misaligned_fields


def _wire_value(value: int, width: int | None) -> int:
    """Use the same bits from a raw snapshot and a decoded captured event."""
    return value & ((1 << width) - 1) if type(width) is int and width > 0 else value


def evaluate_command(
    command: Mapping[str, Any], opcode: int, fields: Mapping[str, Any],
) -> CommandDecision:
    """Classify a payload and its bound metadata independently of transport or DUT state."""
    width = command.get("payload_width")
    legal_values = {_wire_value(int(value), width) for value in command.get("legal_values", ())}
    if not legal_values:
        return CommandDecision(None)
    if _wire_value(opcode, width) not in legal_values:
        return CommandDecision(False)

    misaligned = []
    for field in command.get("metadata_fields", ()):
        alignment = field.get("word_stride_bytes")
        if field.get("address_role") != "base" or alignment is None:
            continue
        signal = str(field.get("signal", ""))
        if type(alignment) is not int or alignment < 1:
            raise CommandLegalityError(f"Command base field {signal!r} requires a positive integer alignment")
        if signal not in fields:
            raise CommandLegalityError(f"Accepted command is missing bound metadata field {signal!r}")
        if _wire_value(int(fields[signal]), field.get("width_bits")) % alignment:
            misaligned.append(signal)
    return CommandDecision(True, tuple(misaligned))


def command_events_for_attribution(command: Mapping[str, Any], events):
    """Filter observed events when the frozen contract supplies a legality rule."""
    if not command.get("legal_values"):
        return list(events)
    payload = str(command.get("signals", {}).get("payload", ""))
    eligible = []
    for event in events:
        fields = event.get("signal_values", {})
        opcode = fields.get(payload, event.get("payload", event.get("value")))
        if opcode is None:
            raise CommandLegalityError(f"Accepted command is missing bound opcode field {payload!r}")
        if evaluate_command(command, int(opcode), fields).may_start_job:
            eligible.append(event)
    return eligible
