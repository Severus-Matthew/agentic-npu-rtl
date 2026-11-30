"""AXI4-Stream packet-length bins, sample logic and applicable partitions."""

from __future__ import annotations

from typing import Any, Mapping

from ..._shared.applicability import diagnostic_bin


_BINS = (
    (
        "single_beat",
        "Accepted beat starts and ends a packet.",
        lambda beats: beats == 1,
    ),
    (
        "multi_beat",
        "TLAST ends a packet after at least two accepted beats.",
        lambda beats: beats >= 2,
    ),
)


def packet_length_bins() -> list[dict[str, Any]]:
    return [{"name": name, "intent": intent} for name, intent, _ in _BINS]


def sample_packet_length(
    lengths: dict[tuple[int, int], int], stream: tuple[int, int], *, last: bool
) -> list[str]:
    lengths[stream] = lengths.get(stream, 0) + 1
    if not last:
        return []
    length = lengths.pop(stream)
    return [name for name, _, matches in _BINS if matches(length)]


def apply_packet_length_applicability(
    item: dict[str, Any], capabilities: Mapping[str, Any]
) -> None:
    """Keep impossible packet partitions diagnostic under an explicit length relation.

    This uses declared complete-packet semantics, never a design name, bus-width
    heuristic, generated stimulus, or a missing runtime hit. Reset-aborted
    fragments are not complete packets. Unknown solver results retain the bin.
    """
    multiple = capabilities.get("packet_length_multiple")
    if multiple is None:
        return
    if type(multiple) is not int or multiple < 1:
        raise ValueError(
            "protocol_capability.packet_length_multiple must be a positive integer"
        )
    import z3

    beats = z3.Int("complete_packet_beats")
    legal = (beats >= 1, beats % multiple == 0)
    partitions = {name: matches(beats) for name, _, matches in _BINS}
    updated = []
    for bin_spec in item["bins"]:
        predicate = partitions.get(str(bin_spec["name"]))
        if predicate is None:
            updated.append(bin_spec)
            continue
        solver = z3.Solver()
        solver.set(timeout=1000)
        solver.add(*legal, predicate)
        if solver.check() == z3.unsat:
            diagnostic = diagnostic_bin(
                bin_spec,
                f"protocol_capability.packet_length_multiple={multiple}",
            )
            diagnostic["applicability"]["proof"] = {
                "solver_status": "unsat",
                "unit": "accepted complete-packet transfers",
                "constraints": [str(x) for x in (*legal, predicate)],
            }
            updated.append(diagnostic)
        else:
            updated.append(bin_spec)
    item["bins"] = updated
