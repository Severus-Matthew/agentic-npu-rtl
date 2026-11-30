"""Reference arithmetic and event traces for attention_qk."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Sequence

from ...errors import CanonicalOperationError
from ...integer_arithmetic import (
    reduction_trace as _reduction_trace,
    wrap_integer as _wrap,
)

from ..dot_product import product_terms

if TYPE_CHECKING:
    import z3


def symbolic_qk_score(
    query: Sequence[z3.ArithRef],
    key: Sequence[z3.ArithRef],
    *,
    accumulator_dtype: Mapping[str, Any],
    reduction_conversion: str,
    initial: int = 0,
) -> tuple[z3.ArithRef, tuple[z3.ArithRef, ...], tuple[z3.ArithRef, ...]]:
    """Build a QK score from caller-supplied symbolic query and key vectors."""
    from ...symbolic_arithmetic import symbolic_reduction_trace

    return symbolic_reduction_trace(
        product_terms(query, key),
        accumulator_dtype,
        reduction_conversion,
        initial=initial,
    )


def integer_qk_score_events(
    query: Sequence[int],
    key: Sequence[int],
    *,
    query_count: int,
    key_count: int,
    feature_count: int,
    score_accumulator_dtype: Mapping[str, Any],
    score_reduction_conversion: str,
    result_dtype: Mapping[str, Any],
    result_conversion: str,
) -> list[dict[str, Any]]:
    """Evaluate raw row-major ``Q*K^T`` scores and retain each reduction trace."""

    events: list[dict[str, Any]] = []
    for query_index in range(query_count):
        for key_index in range(key_count):
            terms = product_terms(
                [
                    query[query_index * feature_count + depth]
                    for depth in range(feature_count)
                ],
                [
                    key[key_index * feature_count + depth]
                    for depth in range(feature_count)
                ],
            )
            score, mathematical, converted = _reduction_trace(
                terms,
                score_accumulator_dtype,
                score_reduction_conversion,
            )
            result_value = score
            if result_conversion == "wrap_twos_complement":
                result_value = _wrap(result_value, result_dtype)
            elif result_conversion != "exact":
                raise CanonicalOperationError(
                    f"Unsupported QK score result conversion {result_conversion!r}"
                )
            events.append(
                {
                    "coordinate": [query_index, key_index],
                    "product_terms": list(terms),
                    "mathematical_reduction_prefixes": list(mathematical),
                    "converted_reduction_prefixes": list(converted),
                    "reduction_final": score,
                    "result_value": result_value,
                }
            )
    return events
