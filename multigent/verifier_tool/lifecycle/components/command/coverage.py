"""Classify observed legal and illegal command acceptances."""

from __future__ import annotations

from ..._shared.coverage import read, transfer
from .legality import evaluate_command


def sample_command_acceptance(snapshot, commands, obligations):
    """Yield legality and coverage hits for each accepted command."""
    for command in commands:
        signals = command.get("signals", {})
        if not transfer(snapshot, signals):
            continue
        payload = read(snapshot, str(signals["payload"]))
        decision = evaluate_command(command, payload, snapshot)
        hits = []
        for obligation_id, obligation in obligations.items():
            if obligation.get("template") != "command_legality" or decision.opcode_allowed is None:
                continue
            bindings = obligation.get("bindings", {})
            if bindings.get("valid") == signals.get("valid") and bindings.get("ready") == signals.get("ready"):
                hits.append((obligation_id, "legal" if decision.opcode_allowed else "illegal"))
        yield decision, hits
