"""Classify mathematical reduction prefixes before accumulator conversion."""

from collections.abc import Sequence
from operator import eq, gt, lt

# Each entry owns the bound, predicate and representative stimulus target.
_BOUNDARY_BINS = {
    "positive_boundary": (-1, eq, 0),
    "negative_boundary": (0, eq, 0),
    "positive_overflow": (-1, gt, 1),
    "negative_overflow": (0, lt, -1),
}
BIN_NAMES = ("ordinary", *_BOUNDARY_BINS)


def boundary_conditions(prefixes, low: int, high: int, *, any_of=any):
    """Apply the same bounds to integer prefixes or symbolic expressions."""
    limits = (low, high)
    return {
        name: any_of(matches(prefix, limits[bound]) for prefix in prefixes)
        for name, (bound, matches, _) in _BOUNDARY_BINS.items()
    }


def classify(prefixes: Sequence[int], low: int, high: int) -> list[str]:
    return [
        name for name, hit in boundary_conditions(prefixes, low, high).items() if hit
    ] or ["ordinary"]


def boundary_targets(low: int, high: int) -> dict[str, int]:
    limits = (low, high)
    return {
        name: limits[bound] + offset
        for name, (bound, _, offset) in _BOUNDARY_BINS.items()
    }
