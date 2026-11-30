"""Canonical classifiers and coverage predicates for attention_qk."""

from __future__ import annotations

from functools import partial
from typing import Any, Mapping

from ...bin_specs import exact_bin, integer_value_bins
from ...errors import CanonicalOperationError
from ...integer_arithmetic import integer_bounds as _integer_bounds
from ... import reduction_coverage
from ...job import CanonicalOperationJob, _binding_by_role, _dtype
from .model import integer_qk_score_events


def classify(
    job: CanonicalOperationJob,
) -> dict[str, list[Any]]:
    metadata = job.metadata
    query_binding = _binding_by_role(metadata, "query_matrix")
    key_binding = _binding_by_role(metadata, "key_matrix")
    score_binding = _binding_by_role(metadata, "attention_score_matrix")
    qd, kd, sd = [
        list(item["dimensions"]) for item in (query_binding, key_binding, score_binding)
    ]
    if len(qd) != 2 or len(kd) != 2 or qd[1] != kd[1] or sd != [qd[0], kd[0]]:
        raise CanonicalOperationError("integer_qk_score metadata shape is inconsistent")
    arithmetic = metadata.get("arithmetic", {})
    accumulator_dtype = _dtype(metadata, str(arithmetic["score_accumulator_data_type"]))
    events = integer_qk_score_events(
        job.inputs[str(query_binding["data_object"])],
        job.inputs[str(key_binding["data_object"])],
        query_count=job.dimensions[qd[0]],
        key_count=job.dimensions[kd[0]],
        feature_count=job.dimensions[qd[1]],
        score_accumulator_dtype=accumulator_dtype,
        score_reduction_conversion=str(arithmetic["score_reduction_conversion"]),
        result_dtype=score_binding["data_type"],
        result_conversion=str(
            arithmetic.get("result_data_type", {}).get("conversion", "exact")
        ),
    )
    low, high = _integer_bounds(accumulator_dtype)
    accumulation: list[str] = []
    for event in events:
        mathematical = event["mathematical_reduction_prefixes"]
        accumulation.extend(reduction_coverage.classify(mathematical, low, high))
        terms = event["product_terms"]
        mixed = any(v > 0 for v in terms) and any(v < 0 for v in terms)
        if mixed:
            accumulation.append("mixed_sign_terms")
            if sum(terms) == 0 and event["result_value"] == 0:
                accumulation.append("cancellation")
        if terms[-1] != 0 and event["result_value"] != 0 and not any(terms[:-1]):
            accumulation.append("last_term_only")
    return {
        "dimensions": ["fixed"],
        "operand_values": [
            *job.inputs[str(query_binding["data_object"])],
            *job.inputs[str(key_binding["data_object"])],
        ],
        "accumulation": accumulation,
        "attention_scores": [
            (
                "negative_score"
                if int(event["result_value"]) < 0
                else (
                    "zero_score"
                    if int(event["result_value"]) == 0
                    else "positive_score"
                )
            )
            for event in events
        ],
        "numeric_stage_events": events,
    }


def bins_for_concept(
    operation_metadata: Mapping[str, Any], concept: str
) -> list[dict[str, Any]] | None:
    bin_ = partial(exact_bin, concept)
    if concept == "dimensions":
        return [bin_("fixed_shape", "fixed")]
    if concept == "operand_values":
        operand_types = [
            item["data_type"]
            for item in operation_metadata.get("inputs", [])
            if item.get("object_role") in {"query_matrix", "key_matrix"}
        ]
        if not operand_types:
            return None
        low = min(_integer_bounds(item)[0] for item in operand_types)
        high = max(_integer_bounds(item)[1] for item in operand_types)
        return integer_value_bins(concept, low, high, value_label="Q or K operand")
    if concept == "accumulation":
        return [
            bin_(name, name)
            for name in (
                *reduction_coverage.BIN_NAMES,
                "cancellation",
                "mixed_sign_terms",
                "last_term_only",
            )
        ]
    if concept == "attention_scores":
        return [
            bin_(name, name)
            for name in ("zero_score", "positive_score", "negative_score")
        ]
    return None
