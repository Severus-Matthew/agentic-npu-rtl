"""Dispatch protocol coverpoints while retaining per-tracker temporal state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ..components.axi4 import coverage as axi4
from ..components.axi4_lite import coverage as axi4_lite
from ..components.axi4_stream import coverage as axi4_stream
from ..components.ready_valid.coverage import sample_handshake_order


@dataclass(frozen=True)
class CoverageSample:
    state: dict[str, Any]
    cycle: int
    identity: str
    template: str
    snapshot: Mapping[str, Any]
    obligation: Mapping[str, Any]

    @property
    def bindings(self) -> Mapping[str, Any]:
        return self.obligation.get("bindings", {})


_SAMPLERS = {
    "handshake_arrival_order": lambda s: sample_handshake_order(s.state, s.identity, s.snapshot, s.obligation),
    **axi4.SAMPLERS,
    **axi4_lite.SAMPLERS,
    **axi4_stream.SAMPLERS,
}


def protocol_runtime_templates() -> frozenset[str]:
    return frozenset(_SAMPLERS)


class ProtocolCoverageMonitor:
    """Convert observed transfers and temporal relations into named bin hits."""

    def __init__(self, plan: Mapping[str, Any]) -> None:
        self.obligations = {
            str(item["id"]): dict(item)
            for item in plan.get("obligations", [])
            if item.get("template") in _SAMPLERS
        }
        self.state: dict[str, Any] = {}
        self.cycle = 0

    def reset(self) -> None:
        self.state.clear()
        self.cycle = 0

    def sample(
        self,
        snapshot: Mapping[str, Any],
        obligation_ids: set[str] | frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        self.cycle += 1
        result: list[tuple[str, str]] = []
        for identity, obligation in self.obligations.items():
            if obligation_ids is not None and identity not in obligation_ids:
                continue
            template = str(obligation["template"])
            sample = CoverageSample(self.state, self.cycle, identity, template, snapshot, obligation)
            result.extend((identity, hit) for hit in _SAMPLERS[template](sample))
        return result


__all__ = ["ProtocolCoverageMonitor", "protocol_runtime_templates"]
