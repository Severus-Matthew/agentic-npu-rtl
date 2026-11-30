"""Canonical classifiers and coverage predicates for sparse_attention."""

from __future__ import annotations

from functools import partial
from typing import Any, Mapping

from ...bin_specs import exact_bin, integer_value_bins
from ...errors import CanonicalOperationError
from ...integer_arithmetic import integer_bounds as _integer_bounds
from ...job import CanonicalOperationJob, _binding_by_role, _dtype
from ..binary_mask.attention_profile.coverage import SPARSITY_PATTERNS, classify_sparsity_patterns
from .model import integer_sparse_attention_events


def classify(
    job: CanonicalOperationJob,
) -> dict[str, list[Any]]:
    metadata = job.metadata
    query_binding = _binding_by_role(metadata, "query_matrix")
    key_binding = _binding_by_role(metadata, "key_matrix")
    value_binding = _binding_by_role(metadata, "value_matrix")
    mask_binding = _binding_by_role(metadata, "attention_mask")
    output_binding = _binding_by_role(metadata, "attention_result")
    qd, kd, vd, md, od = [
        list(item["dimensions"])
        for item in (
            query_binding,
            key_binding,
            value_binding,
            mask_binding,
            output_binding,
        )
    ]
    if (
        len(qd) != 2
        or len(kd) != 2
        or len(vd) != 2
        or md != [qd[0], kd[0]]
        or od != [qd[0], vd[1]]
        or qd[1] != kd[1]
        or kd[0] != vd[0]
    ):
        raise CanonicalOperationError(
            "integer_sparse_attention metadata shape is inconsistent"
        )
    query_count = job.dimensions[qd[0]]
    key_count = job.dimensions[kd[0]]
    feature_count = job.dimensions[qd[1]]
    value_count = job.dimensions[vd[1]]
    arithmetic = metadata.get("arithmetic", {})
    events = integer_sparse_attention_events(
        job.inputs[str(query_binding["data_object"])],
        job.inputs[str(key_binding["data_object"])],
        job.inputs[str(value_binding["data_object"])],
        job.inputs[str(mask_binding["data_object"])],
        query_count=query_count,
        key_count=key_count,
        feature_count=feature_count,
        value_count=value_count,
        score_accumulator_dtype=_dtype(
            metadata, str(arithmetic["score_accumulator_data_type"])
        ),
        score_reduction_conversion=str(arithmetic["score_reduction_conversion"]),
        scaling=str(arithmetic["scaling"]),
        mask_mode=str(arithmetic["mask_mode"]),
        normalization=str(arithmetic["normalization"]),
        output_accumulator_dtype=_dtype(
            metadata, str(arithmetic["output_accumulator_data_type"])
        ),
        output_reduction_conversion=str(arithmetic["output_reduction_conversion"]),
        result_dtype=output_binding["data_type"],
        result_conversion=str(
            arithmetic.get("result_data_type", {}).get("conversion", "exact")
        ),
    )
    mask_values = job.inputs[str(mask_binding["data_object"])]
    active_scores: list[int] = []
    seen_query_rows: set[int] = set()
    for event in events:
        row = int(event["coordinate"][0])
        if row in seen_query_rows:
            continue
        seen_query_rows.add(row)
        active_scores.extend(
            int(item["score"]) for item in event["scores"] if item["active"]
        )
    score_classes = [
        (
            "negative_score"
            if item < 0
            else "zero_score" if item == 0 else "positive_score"
        )
        for item in active_scores
    ]
    output_classes = [
        (
            "negative_output"
            if int(event["result_value"]) < 0
            else "zero_output" if int(event["result_value"]) == 0 else "positive_output"
        )
        for event in events
    ]
    score_events = [item for event in events for item in event["scores"]]
    stage_handoffs: list[str] = []
    if score_events and all(
        int(item["scaled_score"]) == int(item["qk_score"]) for item in score_events
    ):
        stage_handoffs.append("qk_to_scale_forwarded")
    if any(
        item["active"] and int(item["masked_score"]) == int(item["scaled_score"])
        for item in score_events
    ):
        stage_handoffs.append("active_mask_preserved")
    if any(
        not item["active"]
        and int(item["scaled_score"]) != 0
        and int(item["masked_score"]) == 0
        for item in score_events
    ):
        stage_handoffs.append("inactive_mask_zeroed")
    if score_events and all(
        int(item["normalized_weight"]) == int(item["masked_score"])
        for item in score_events
    ):
        stage_handoffs.append("normalization_bypass_forwarded")
    if any(int(term) != 0 for event in events for term in event["weighted_terms"]):
        stage_handoffs.append("value_reduction_consumed")
    return {
        "dimensions": ["fixed"],
        "operand_values": [
            *job.inputs[str(query_binding["data_object"])],
            *job.inputs[str(key_binding["data_object"])],
            *job.inputs[str(value_binding["data_object"])],
        ],
        "sparsity_patterns": classify_sparsity_patterns(
            mask_values, query_count, key_count
        ),
        "attention_scores": score_classes,
        "stage_handoffs": stage_handoffs,
        "output_values": output_classes,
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
            if item.get("object_role") in {"query_matrix", "key_matrix", "value_matrix"}
        ]
        if not operand_types:
            return None
        low = min(_integer_bounds(item)[0] for item in operand_types)
        high = max(_integer_bounds(item)[1] for item in operand_types)
        return integer_value_bins(concept, low, high, value_label="Q, K, or V operand")
    if concept == "sparsity_patterns":
        return [bin_(name, name) for name in SPARSITY_PATTERNS]
    if concept == "attention_scores":
        return [
            bin_(name, name)
            for name in ("zero_score", "positive_score", "negative_score")
        ]
    if concept == "stage_handoffs":
        return [
            bin_(name, name)
            for name in (
                "qk_to_scale_forwarded",
                "active_mask_preserved",
                "inactive_mask_zeroed",
                "normalization_bypass_forwarded",
                "value_reduction_consumed",
            )
        ]
    if concept == "output_values":
        return [
            bin_(name, name)
            for name in ("zero_output", "positive_output", "negative_output")
        ]
    return None
