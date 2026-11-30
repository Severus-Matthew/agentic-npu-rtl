"""Compose Sparse Attention stages over supplied symbolic operands."""

from __future__ import annotations

from typing import Any, Mapping, NamedTuple, Sequence

import z3

from ...errors import CanonicalOperationError
from ...symbolic_arithmetic import symbolic_result_conversion
from ..binary_mask import symbolic_mask
from ..fixed_point_scale.attention_profile.model import identity_scale
from ..qk_score.model import symbolic_qk_score
from ..value_reduction import symbolic_value_reduction
from .normalization import normalize_weight


class SparseAttentionRow(NamedTuple):
    scores: list[z3.ArithRef]
    weighted_terms: list[z3.ArithRef]
    result: z3.ArithRef


def symbolic_sparse_attention_row(
    query: Sequence[z3.ArithRef],
    keys: Sequence[Sequence[z3.ArithRef]],
    values: Sequence[z3.ArithRef],
    mask: Sequence[z3.ArithRef],
    *,
    score_accumulator_dtype: Mapping[str, Any],
    score_reduction_conversion: str,
    output_accumulator_dtype: Mapping[str, Any],
    output_reduction_conversion: str,
    result_dtype: Mapping[str, Any],
    result_conversion: str,
    scaling: str,
    normalization: str,
    score_initial: int = 0,
    output_initial: int = 0,
) -> SparseAttentionRow:
    """Build one output element from a Q row, K rows, V column, and keep bits."""
    try:
        scores = [
            symbolic_qk_score(
                query,
                key,
                accumulator_dtype=score_accumulator_dtype,
                reduction_conversion=score_reduction_conversion,
                initial=score_initial,
            )[0]
            for key in keys
        ]
    except CanonicalOperationError as exc:
        raise CanonicalOperationError(
            f"cannot symbolically compile score reduction conversion {score_reduction_conversion!r}"
        ) from exc
    weights = [
        normalize_weight(
            symbolic_mask(identity_scale(score, scaling), bit), normalization
        )
        for score, bit in zip(scores, mask, strict=True)
    ]
    try:
        terms, accumulator = symbolic_value_reduction(
            weights,
            values,
            output_accumulator_dtype,
            output_reduction_conversion,
            initial=output_initial,
        )
    except CanonicalOperationError as exc:
        raise CanonicalOperationError(
            f"cannot symbolically compile output reduction conversion {output_reduction_conversion!r}"
        ) from exc
    try:
        result = symbolic_result_conversion(
            accumulator, result_dtype, result_conversion
        )
    except CanonicalOperationError as exc:
        raise CanonicalOperationError(
            f"cannot symbolically compile result conversion {result_conversion!r}"
        ) from exc
    return SparseAttentionRow(scores, terms, result)
