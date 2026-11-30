"""Assemble Sparse Attention output events from normalized weights."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ...errors import CanonicalOperationError
from ...integer_arithmetic import wrap_integer as _wrap
from ..value_reduction import (
    symbolic_value_reduction as symbolic_value_reduction,
    value_reduction as value_reduction,
)


def integer_attention_value_events(
    normalized_events: Sequence[Mapping[str, Any]],
    value: Sequence[int],
    *,
    query_count: int,
    key_count: int,
    value_count: int,
    output_accumulator_dtype: Mapping[str, Any],
    output_reduction_conversion: str,
    result_dtype: Mapping[str, Any],
    result_conversion: str,
) -> list[dict[str, Any]]:
    """Reduce normalized attention weights against V in row-major order."""

    rows: list[list[dict[str, Any]]] = [[] for _ in range(query_count)]
    for event in normalized_events:
        query_index, key_index = map(int, event["coordinate"])
        rows[query_index].append({**dict(event), "key_index": key_index})
    if any(len(row) != key_count for row in rows):
        raise CanonicalOperationError(
            "attention stage composition lost a QK coordinate"
        )
    for row in rows:
        row.sort(key=lambda item: int(item["key_index"]))

    events: list[dict[str, Any]] = []
    for query_index, row in enumerate(rows):
        active_count = sum(int(item["active"]) for item in row)
        for value_index in range(value_count):
            weighted_terms, output_value, mathematical, converted = value_reduction(
                [int(item["normalized_weight"]) for item in row],
                [
                    value[int(item["key_index"]) * value_count + value_index]
                    for item in row
                ],
                output_accumulator_dtype,
                output_reduction_conversion,
            )
            result_value = output_value
            if result_conversion == "wrap_twos_complement":
                result_value = _wrap(result_value, result_dtype)
            elif result_conversion != "exact":
                raise CanonicalOperationError(
                    f"Unsupported sparse-attention result conversion {result_conversion!r}"
                )
            scores = [
                {
                    **dict(item),
                    "score": int(item["qk_score"]),
                }
                for item in row
            ]
            events.append(
                {
                    "coordinate": [query_index, value_index],
                    "active_key_count": active_count,
                    "scores": scores,
                    "weighted_terms": weighted_terms,
                    "mathematical_output_prefixes": list(mathematical),
                    "converted_output_prefixes": list(converted),
                    "result_value": result_value,
                    "stage_trace": {
                        "qk_score": [
                            {
                                "coordinate": list(item["coordinate"]),
                                "product_terms": list(item["product_terms"]),
                                "result_value": int(item["qk_score"]),
                            }
                            for item in row
                        ],
                        "scale": [int(item["scaled_score"]) for item in row],
                        "mask": [int(item["masked_score"]) for item in row],
                        "normalization": [
                            int(item["normalized_weight"]) for item in row
                        ],
                        "value_reduction": {
                            "weighted_terms": list(weighted_terms),
                            "result_value": result_value,
                        },
                    },
                }
            )
    return events
