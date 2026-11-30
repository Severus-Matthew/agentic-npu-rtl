"""Dot-product terms for concrete and symbolic vector operands."""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence, TypeVar

from ..._shared.primitive_profile import Operand, PrimitiveProfile
from ...integer_arithmetic import reduction_trace

if TYPE_CHECKING:
    import z3

Scalar = TypeVar("Scalar", int, "z3.ArithRef")


def product_terms(left: Sequence[Scalar], right: Sequence[Scalar]) -> list[Scalar]:
    """Pair the supplied vectors in their declared reduction order."""
    return [a * b for a, b in zip(left, right, strict=True)]


PROFILE = PrimitiveProfile(
    "dot_product", (Operand("left_operand", "left_values"), Operand("right_operand", "right_values")), "result",
    lambda columns, spec: reduction_trace(product_terms(*columns), spec["accumulator_data_type"], spec["reduction_conversion"])[0],
    TYPE_FIELDS=("accumulator_data_type", "result_data_type"), reduction=True,
)
