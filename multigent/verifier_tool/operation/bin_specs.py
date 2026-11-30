"""Shared constructors for canonical coverage predicates."""

from __future__ import annotations

from typing import Any


def exact_bin(concept: str, name: str, value: Any) -> dict[str, Any]:
    return {
        "name": name,
        "intent": f"Observe canonical {concept} class {name} from a checked job.",
        "predicate": {"op": "eq", "args": [value]},
    }


def unique_predicates(bins: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Avoid duplicate semantic bins for degenerate integer domains."""

    result: list[dict[str, Any]] = []
    predicates: set[str] = set()
    for item in bins:
        key = repr(item.get("predicate"))
        if key not in predicates:
            result.append(item)
            predicates.add(key)
    return result


def integer_value_bins(
    concept: str,
    low: int,
    high: int,
    *,
    value_label: str,
) -> list[dict[str, Any]]:
    """Create the canonical value classes for a declared integer domain."""
    bins = [exact_bin(concept, "zero", 0)]
    if high >= 1:
        bins.append(
            {
                "name": "positive",
                "intent": f"Observe a positive {value_label}.",
                "predicate": {"op": "between", "args": [1, high]},
            }
        )
    if low < 0:
        bins.append(
            {
                "name": "negative",
                "intent": f"Observe a negative {value_label}.",
                "predicate": {"op": "between", "args": [low, -1]},
            }
        )
    bins.extend(
        [exact_bin(concept, "minimum", low), exact_bin(concept, "maximum", high)]
    )
    return unique_predicates(bins)
