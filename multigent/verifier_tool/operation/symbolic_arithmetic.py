"""Composable integer conversions and reductions over Z3 expressions."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import z3

from .errors import CanonicalOperationError


def symbolic_wrap(value: z3.ArithRef, dtype: Mapping[str, Any]) -> z3.ArithRef:
    width = int(dtype["width_bits"])
    modulus = 1 << width
    unsigned = value % modulus
    if bool(dtype["signed"]):
        sign = 1 << (width - 1)
        return z3.If(unsigned >= sign, unsigned - modulus, unsigned)
    return unsigned


def symbolic_reduction_trace(
    terms: Sequence[z3.ArithRef],
    accumulator_dtype: Mapping[str, Any],
    conversion: str,
    *,
    initial: int = 0,
) -> tuple[z3.ArithRef, tuple[z3.ArithRef, ...], tuple[z3.ArithRef, ...]]:
    """Return the symbolic accumulator and its exact and converted prefixes."""
    value = reference = z3.IntVal(initial)
    mathematical = []
    converted = []
    for term in terms:
        reference = reference + term
        mathematical.append(reference)
        value = value + term
        if conversion == "wrap_twos_complement_after_each_add":
            value = symbolic_wrap(value, accumulator_dtype)
        elif conversion != "exact":
            raise CanonicalOperationError(
                f"Unsupported reduction conversion {conversion!r}"
            )
        converted.append(value)
    return value, tuple(mathematical), tuple(converted)


def symbolic_result_conversion(
    value: z3.ArithRef,
    dtype: Mapping[str, Any],
    conversion: str,
) -> z3.ArithRef:
    if conversion == "wrap_twos_complement":
        return symbolic_wrap(value, dtype)
    if conversion == "exact":
        return value
    raise CanonicalOperationError(f"Unsupported result conversion {conversion!r}")
