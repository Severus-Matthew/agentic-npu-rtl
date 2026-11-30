"""Reference arithmetic and event traces for sparse_attention."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..binary_mask.attention_profile.model import integer_attention_mask_events
from ..fixed_point_scale.attention_profile.model import integer_attention_scale_events
from ..qk_score.model import integer_qk_score_events
from .normalization import integer_attention_normalization_events
from .value_trace import integer_attention_value_events


def integer_sparse_attention_events(
    query: Sequence[int],
    key: Sequence[int],
    value: Sequence[int],
    mask: Sequence[int],
    *,
    query_count: int,
    key_count: int,
    feature_count: int,
    value_count: int,
    score_accumulator_dtype: Mapping[str, Any],
    score_reduction_conversion: str,
    scaling: str,
    mask_mode: str,
    normalization: str,
    output_accumulator_dtype: Mapping[str, Any],
    output_reduction_conversion: str,
    result_dtype: Mapping[str, Any],
    result_conversion: str,
) -> list[dict[str, Any]]:
    """Compose QK, scale, mask, normalization, and value stages.

    This restricted profile deliberately selects identity scaling and no
    normalization, but still models those boundaries explicitly.  That keeps the
    end-to-end oracle assembled from stage contracts instead of maintaining a
    second private implementation of Q*K^T.
    """

    qk_events = integer_qk_score_events(
        query,
        key,
        query_count=query_count,
        key_count=key_count,
        feature_count=feature_count,
        score_accumulator_dtype=score_accumulator_dtype,
        score_reduction_conversion=score_reduction_conversion,
        result_dtype=score_accumulator_dtype,
        result_conversion="exact",
    )
    scaled_events = integer_attention_scale_events(qk_events, scaling=scaling)
    masked_events = integer_attention_mask_events(
        scaled_events,
        mask,
        query_count=query_count,
        key_count=key_count,
        mask_mode=mask_mode,
    )
    normalized_events = integer_attention_normalization_events(
        masked_events,
        normalization=normalization,
    )
    return integer_attention_value_events(
        normalized_events,
        value,
        query_count=query_count,
        key_count=key_count,
        value_count=value_count,
        output_accumulator_dtype=output_accumulator_dtype,
        output_reduction_conversion=output_reduction_conversion,
        result_dtype=result_dtype,
        result_conversion=result_conversion,
    )
