"""Arithmetic-floor scaling with caller-supplied fixed-point parameters."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._shared.primitive_profile import Operand, PrimitiveProfile

if TYPE_CHECKING:
    import z3


def scale_value(value: int, multiplier: int, shift: int) -> tuple[int, int]:
    """Return the exact product and its floor division by ``2**shift``."""
    product = value * multiplier
    return product, product // (1 << shift)


def symbolic_scale(value: z3.ArithRef, multiplier: int, shift: int) -> tuple[z3.ArithRef, z3.ArithRef]:
    """Return the same product and scaled value as Z3 integer expressions."""
    product = value * multiplier
    return product, product / (1 << shift)


PROFILE = PrimitiveProfile(
    "fixed_point_scale", (Operand("value", "input_values"),), "result",
    lambda values, spec: scale_value(values[0], spec["scale_multiplier"], spec["scale_shift"])[1],
)
