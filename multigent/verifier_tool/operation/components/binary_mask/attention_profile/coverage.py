"""Canonical classifiers and coverage predicates for attention_mask."""

from __future__ import annotations

from functools import partial
from typing import Any, Mapping, Sequence

from ....bin_specs import exact_bin, integer_value_bins
from ....errors import CanonicalOperationError
from ....integer_arithmetic import integer_bounds as _integer_bounds
from ....job import CanonicalOperationJob, _binding_by_role
from .model import binary_attention_mask_events


SPARSITY_PATTERNS = ("empty_row", "singleton_row", "partial_row", "dense_row")


def classify_sparsity_patterns(
    mask_values: Sequence[int],
    query_count: int,
    key_count: int,
) -> list[str]:
    patterns: list[str] = []
    for row in range(query_count):
        active = sum(mask_values[row * key_count : (row + 1) * key_count])
        patterns.append(
            "empty_row"
            if active == 0
            else (
                "singleton_row"
                if active == 1
                else "dense_row" if active == key_count else "partial_row"
            )
        )
    return patterns


def classify(
    job: CanonicalOperationJob,
) -> dict[str, list[Any]]:
    metadata = job.metadata
    score_binding = _binding_by_role(metadata, "scaled_attention_score_matrix")
    mask_binding = _binding_by_role(metadata, "attention_mask")
    result_binding = _binding_by_role(metadata, "masked_attention_score_matrix")
    dimensions = list(score_binding["dimensions"])
    if (
        len(dimensions) != 2
        or list(mask_binding["dimensions"]) != dimensions
        or list(result_binding["dimensions"]) != dimensions
    ):
        raise CanonicalOperationError(
            "binary_attention_mask metadata shape is inconsistent"
        )
    query_count = job.dimensions[dimensions[0]]
    key_count = job.dimensions[dimensions[1]]
    arithmetic = metadata.get("arithmetic", {})
    events = binary_attention_mask_events(
        job.inputs[str(score_binding["data_object"])],
        job.inputs[str(mask_binding["data_object"])],
        query_count=query_count,
        key_count=key_count,
        mask_mode=str(arithmetic["mask_mode"]),
        result_dtype=result_binding["data_type"],
        result_conversion=str(
            arithmetic.get("result_data_type", {}).get("conversion", "exact")
        ),
    )
    mask_values = job.inputs[str(mask_binding["data_object"])]
    effects: list[str] = []
    if any(
        event["active"] and int(event["result_value"]) == int(event["scaled_score"])
        for event in events
    ):
        effects.append("active_score_preserved")
    if any(
        not event["active"]
        and int(event["scaled_score"]) != 0
        and int(event["result_value"]) == 0
        for event in events
    ):
        effects.append("inactive_nonzero_zeroed")
    for name, predicate in (
        (
            "active_zero_preserved",
            lambda e: e["active"] and e["scaled_score"] == 0 and e["result_value"] == 0,
        ),
        (
            "inactive_positive_zeroed",
            lambda e: not e["active"]
            and e["scaled_score"] > 0
            and e["result_value"] == 0,
        ),
        (
            "inactive_negative_zeroed",
            lambda e: not e["active"]
            and e["scaled_score"] < 0
            and e["result_value"] == 0,
        ),
    ):
        if any(predicate(event) for event in events):
            effects.append(name)
    return {
        "dimensions": ["fixed"],
        "score_values": [int(event["scaled_score"]) for event in events],
        "mask_values": [
            "keep" if int(event["mask_value"]) == 1 else "drop" for event in events
        ],
        "sparsity_patterns": classify_sparsity_patterns(
            mask_values, query_count, key_count
        ),
        "masked_values": [
            (
                "negative_masked"
                if int(event["result_value"]) < 0
                else (
                    "zero_masked"
                    if int(event["result_value"]) == 0
                    else "positive_masked"
                )
            )
            for event in events
        ],
        "mask_effects": effects,
        "numeric_stage_events": events,
    }


def bins_for_concept(
    operation_metadata: Mapping[str, Any], concept: str
) -> list[dict[str, Any]] | None:
    bin_ = partial(exact_bin, concept)
    if concept == "dimensions":
        return [bin_("fixed_shape", "fixed")]
    if concept == "score_values":
        score_types = [
            item["data_type"]
            for item in operation_metadata.get("inputs", [])
            if item.get("object_role") == "scaled_attention_score_matrix"
        ]
        if len(score_types) != 1:
            return None
        low, high = _integer_bounds(score_types[0])
        return integer_value_bins(
            concept, low, high, value_label="scaled attention score"
        )
    if concept == "mask_values":
        return [bin_("drop", "drop"), bin_("keep", "keep")]
    if concept == "sparsity_patterns":
        return [bin_(name, name) for name in SPARSITY_PATTERNS]
    if concept == "masked_values":
        return [
            bin_(name, name)
            for name in ("zero_masked", "positive_masked", "negative_masked")
        ]
    if concept == "mask_effects":
        return [
            bin_(name, name)
            for name in (
                "active_score_preserved",
                "inactive_nonzero_zeroed",
                "active_zero_preserved",
                "inactive_positive_zeroed",
                "inactive_negative_zeroed",
            )
        ]
    return None
