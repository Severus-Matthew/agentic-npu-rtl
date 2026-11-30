"""Canonical classifiers and coverage predicates for attention_scale."""

from __future__ import annotations

from functools import partial
from typing import Any, Mapping

from ....bin_specs import exact_bin, integer_value_bins
from ....errors import CanonicalOperationError
from ....integer_arithmetic import integer_bounds as _integer_bounds
from ....job import CanonicalOperationJob, _binding_by_role
from .model import fixed_point_attention_scale_events


def classify(
    job: CanonicalOperationJob,
) -> dict[str, list[Any]]:
    metadata = job.metadata
    score_binding = _binding_by_role(metadata, "attention_score_matrix")
    result_binding = _binding_by_role(metadata, "scaled_attention_score_matrix")
    score_dimensions = list(score_binding["dimensions"])
    if (
        len(score_dimensions) != 2
        or list(result_binding["dimensions"]) != score_dimensions
    ):
        raise CanonicalOperationError(
            "fixed_point_attention_scale metadata shape is inconsistent"
        )
    arithmetic = metadata.get("arithmetic", {})
    events = fixed_point_attention_scale_events(
        job.inputs[str(score_binding["data_object"])],
        query_count=job.dimensions[score_dimensions[0]],
        key_count=job.dimensions[score_dimensions[1]],
        scale_multiplier=int(arithmetic["scale_multiplier"]),
        scale_shift=int(arithmetic["scale_shift"]),
        rounding=str(arithmetic["rounding"]),
        result_dtype=result_binding["data_type"],
        result_conversion=str(
            arithmetic.get("result_data_type", {}).get("conversion", "exact")
        ),
    )
    attenuation: list[str] = []
    for event in events:
        score = int(event["score"])
        result = int(event["result_value"])
        if score == 0 and result == 0:
            attenuation.append("zero_preserved")
        if score != 0 and abs(result) < abs(score):
            attenuation.append("magnitude_reduced")
    return {
        "dimensions": ["fixed"],
        "score_values": [int(event["score"]) for event in events],
        "rounding": [str(event["rounding_class"]) for event in events],
        "scaled_values": [
            (
                "negative_scaled"
                if int(event["result_value"]) < 0
                else (
                    "zero_scaled"
                    if int(event["result_value"]) == 0
                    else "positive_scaled"
                )
            )
            for event in events
        ],
        "attenuation": attenuation,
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
            if item.get("object_role") == "attention_score_matrix"
        ]
        if len(score_types) != 1:
            return None
        low, high = _integer_bounds(score_types[0])
        return integer_value_bins(
            concept, low, high, value_label="unscaled attention score"
        )
    if concept == "rounding":
        return [
            bin_(name, name)
            for name in (
                "exact",
                "positive_fraction_discarded",
                "negative_fraction_discarded",
            )
        ]
    if concept == "scaled_values":
        return [
            bin_(name, name)
            for name in ("zero_scaled", "positive_scaled", "negative_scaled")
        ]
    if concept == "attenuation":
        return [bin_(name, name) for name in ("zero_preserved", "magnitude_reduced")]
    return None
