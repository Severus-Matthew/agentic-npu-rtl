"""Integer bounds, conversion and reduction traces shared by operation models."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .errors import CanonicalOperationError


def integer_bounds(dtype: Mapping[str, Any]) -> tuple[int, int]:
    width = int(dtype["width_bits"])
    signed = bool(dtype["signed"])
    return (-(1 << (width - 1)), (1 << (width - 1)) - 1) if signed else (0, (1 << width) - 1)


def wrap_integer(value: int, dtype: Mapping[str, Any]) -> int:
    width = int(dtype["width_bits"])
    mask = (1 << width) - 1
    result = value & mask
    if bool(dtype["signed"]) and result & (1 << (width - 1)):
        result -= 1 << width
    return result


def reduction_trace(
    terms: Sequence[int],
    accumulator_dtype: Mapping[str, Any],
    conversion: str,
) -> tuple[int, tuple[int, ...], tuple[int, ...]]:
    """Return final accumulator plus mathematical and converted prefix traces."""

    mathematical: list[int] = []
    converted: list[int] = []
    value = 0
    reference = 0
    for term in terms:
        reference += int(term)
        mathematical.append(reference)
        value += int(term)
        if conversion == "wrap_twos_complement_after_each_add":
            value = wrap_integer(value, accumulator_dtype)
        elif conversion != "exact":
            raise CanonicalOperationError(
                f"Unsupported reduction conversion {conversion!r}"
            )
        converted.append(value)
    return value, tuple(mathematical), tuple(converted)
