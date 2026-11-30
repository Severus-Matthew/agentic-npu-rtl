"""Weighted reductions over explicit weight and value operands."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Sequence

from ..._shared.primitive_profile import Operand, PrimitiveProfile
from ...integer_arithmetic import reduction_trace
from ..dot_product import product_terms

if TYPE_CHECKING:
    import z3


def value_reduction(
    weights: Sequence[int],
    values: Sequence[int],
    accumulator_dtype: Mapping[str, Any],
    conversion: str,
) -> tuple[list[int], int, tuple[int, ...], tuple[int, ...]]:
    terms = product_terms(weights, values)
    return (terms, *reduction_trace(terms, accumulator_dtype, conversion))


def symbolic_value_reduction(
    weights: Sequence[z3.ArithRef],
    values: Sequence[z3.ArithRef],
    accumulator_dtype: Mapping[str, Any],
    conversion: str,
    *,
    initial: int = 0,
) -> tuple[list[z3.ArithRef], z3.ArithRef]:
    from ...symbolic_arithmetic import symbolic_reduction_trace

    terms = product_terms(weights, values)
    accumulator, _, _ = symbolic_reduction_trace(
        terms, accumulator_dtype, conversion, initial=initial
    )
    return terms, accumulator


def _reduce_values(columns, spec):
    weights, values = columns
    _, result, _, _ = value_reduction(
        weights, values, spec["accumulator_data_type"], spec["reduction_conversion"]
    )
    return result


PROFILE = PrimitiveProfile(
    "value_reduction",
    (Operand("weights", "weight_values"), Operand("values", "input_values")),
    "result",
    _reduce_values,
    TYPE_FIELDS=("accumulator_data_type", "result_data_type"),
    reduction=True,
    aliases=("weighted_reduction",),
)
