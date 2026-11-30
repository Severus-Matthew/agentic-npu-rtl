"""Canonical MatMul trace and final output conversion."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterator, Mapping, Sequence

from ...composition import apply_post_operations
from ...errors import CanonicalOperationError
from ...integer_arithmetic import reduction_trace, wrap_integer

from ..dot_product import product_terms

if TYPE_CHECKING:
    import z3


def matrix_product_events(
    a: Sequence[int],
    b: Sequence[int],
    *,
    m: int,
    k: int,
    n: int,
    accumulator_dtype: Mapping[str, Any],
    reduction_conversion: str,
) -> Iterator[dict[str, Any]]:
    """Compute the raw MatMul independently of any consumer or post-operation."""
    for row in range(m):
        for column in range(n):
            terms = product_terms(
                [a[row * k + depth] for depth in range(k)],
                [b[depth * n + column] for depth in range(k)],
            )
            value, mathematical, converted = reduction_trace(
                terms, accumulator_dtype, reduction_conversion
            )
            yield {
                "coordinate": [row, column],
                "product_terms": terms,
                "mathematical_reduction_prefixes": list(mathematical),
                "converted_reduction_prefixes": list(converted),
                "reduction_final": value,
            }


def symbolic_matrix_element(
    row: Sequence[z3.ArithRef],
    column: Sequence[z3.ArithRef],
    *,
    accumulator_dtype: Mapping[str, Any],
    reduction_conversion: str,
    initial: int = 0,
) -> z3.ArithRef:
    """Build one accumulator from the supplied symbolic row and column."""
    from ...symbolic_arithmetic import symbolic_reduction_trace

    return symbolic_reduction_trace(
        product_terms(row, column),
        accumulator_dtype,
        reduction_conversion,
        initial=initial,
    )[0]


def integer_matrix_multiply_events(
    a: Sequence[int],
    b: Sequence[int],
    bias: Sequence[int],
    *,
    m: int,
    k: int,
    n: int,
    accumulator_dtype: Mapping[str, Any],
    reduction_conversion: str,
    post_operations: Mapping[str, Any],
    resolved_stage_order: Sequence[str],
    bias_conversion: str,
    result_dtype: Mapping[str, Any] | None = None,
    result_conversion: str = "exact",
) -> list[dict[str, Any]]:
    """Evaluate the MatMul with its ordered post-operations and result conversion."""
    output = []
    for event in matrix_product_events(
        a,
        b,
        m=m,
        k=k,
        n=n,
        accumulator_dtype=accumulator_dtype,
        reduction_conversion=reduction_conversion,
    ):
        column = event["coordinate"][1]
        (
            value,
            bias_excursion,
            activation_value,
            quantization_trace,
            formula_stage_values,
        ) = apply_post_operations(
            event["reduction_final"],
            bias=bias[column] if bias else 0,
            accumulator_dtype=accumulator_dtype,
            stages=post_operations,
            stage_order=resolved_stage_order,
            bias_conversion=bias_conversion,
            result_dtype=result_dtype,
        )
        result_value = value
        if result_conversion == "wrap_twos_complement":
            result_value = wrap_integer(value, result_dtype or accumulator_dtype)
        elif result_conversion != "exact":
            raise CanonicalOperationError(
                f"Unsupported result conversion {result_conversion!r}"
            )
        output.append(
            {
                **event,
                "bias_excursion": bias_excursion,
                "pre_activation": activation_value,
                "quantization": quantization_trace,
                "formula_stages": formula_stage_values,
                "result_value": result_value,
            }
        )
    return output
