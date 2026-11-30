"""Transfer counts shared by lifecycle phase and coverage tracking."""

from __future__ import annotations

import math
from typing import Any, Mapping


def _expected_elements(binding: Mapping[str, Any], dimensions: Mapping[str, Any]) -> int:
    values = [dimensions.get(str(axis)) for axis in binding.get("dimensions", [])]
    return math.prod(map(int, values)) if values and all(isinstance(value, int) for value in values) else 1

def expected_transfers(
    binding: Mapping[str, Any], dimensions: Mapping[str, Any]
) -> int:
    elements = _expected_elements(binding, dimensions)
    mapping = binding.get("memory_mapping", {})
    per_word = mapping.get("elements_per_word") if isinstance(mapping, Mapping) else None
    return (
        (elements + int(per_word) - 1) // int(per_word)
        if isinstance(per_word, int) and per_word > 0
        else elements
    )


def read(snapshot: Mapping[str, Any], name: str) -> int:
    if name not in snapshot:
        raise ValueError(f"lifecycle coverage snapshot is missing {name!r}")
    return int(snapshot[name])

def transfer(snapshot: Mapping[str, Any], signals: Mapping[str, Any]) -> bool:
    return bool(read(snapshot, str(signals["valid"]))) and bool(
        read(snapshot, str(signals["ready"]))
    )
