"""Classify accepted dense MatMul jobs and their arithmetic traces."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .... import reduction_coverage as accumulation
from ....errors import CanonicalOperationError
from ....integer_arithmetic import integer_bounds as _integer_bounds
from ....job import CanonicalOperationJob, _binding_by_role, _dtype
from ... import relu
from ..model import integer_matrix_multiply_events


def classify(job: CanonicalOperationJob) -> dict[str, list[Any]]:
    metadata = job.metadata
    left = _binding_by_role(metadata, "left_operand_matrix")
    right = _binding_by_role(metadata, "right_operand_matrix")
    output = _binding_by_role(metadata, "result_matrix")
    a = job.inputs[str(left["data_object"])]
    b = job.inputs[str(right["data_object"])]
    left_dims, right_dims, out_dims = (
        left["dimensions"],
        right["dimensions"],
        output["dimensions"],
    )
    if len(left_dims) != 2 or len(right_dims) != 2 or len(out_dims) != 2:
        raise CanonicalOperationError(
            "integer_matrix_multiply requires rank-2 A, B, and Y"
        )
    m = job.dimensions[left_dims[0]]
    k = job.dimensions[left_dims[1]]
    if right_dims[0] != left_dims[1]:
        raise CanonicalOperationError("GEMM reduction dimension mismatch in metadata")
    n = job.dimensions[right_dims[1]]
    if out_dims != [left_dims[0], right_dims[1]]:
        raise CanonicalOperationError(
            "GEMM result dimensions do not match A/B metadata"
        )

    arithmetic = metadata.get("arithmetic", {})
    accumulator_name = arithmetic.get("accumulator_data_type")
    accumulator_dtype = _dtype(metadata, str(accumulator_name))
    low, high = _integer_bounds(accumulator_dtype)
    post_operations: Mapping[str, Any] = arithmetic.get("post_operations", {})
    resolved_order: Sequence[str] = arithmetic.get("resolved_stage_order", [])
    bias_binding = next(
        (
            item
            for item in metadata.get("inputs", [])
            if any(
                stage.get("kind") == "bias_add"
                and stage.get("data_object") == item.get("data_object")
                for stage in post_operations.values()
            )
        ),
        None,
    )
    bias = job.inputs[str(bias_binding["data_object"])] if bias_binding else ()

    has_relu = any(stage.get("kind") == "relu" for stage in post_operations.values())
    has_quantization = any(
        stage.get("kind") == "affine_quantize" for stage in post_operations.values()
    )
    events = integer_matrix_multiply_events(
        a,
        b,
        bias,
        m=m,
        k=k,
        n=n,
        accumulator_dtype=accumulator_dtype,
        reduction_conversion=str(arithmetic.get("reduction_conversion", "exact")),
        post_operations=post_operations,
        resolved_stage_order=resolved_order,
        bias_conversion=str(arithmetic.get("bias_conversion", "exact")),
        result_dtype=output["data_type"] if has_quantization else None,
        # Classification is about the accumulator pipeline (excursions,
        # boundaries, activation sign) -- it never looks at the converted
        # output dtype, so result_conversion is left at its "exact" default.
    )

    accum_classes: list[str] = []
    numeric_stage_events: list[dict[str, Any]] = []
    pre_activation: list[int] = []
    quantization_classes: list[str] = []
    for event in events:
        mathematical_prefixes = event["mathematical_reduction_prefixes"]
        reduction_excursion = any(
            item < low or item > high for item in mathematical_prefixes
        )
        reduction_boundary = any(item in {low, high} for item in mathematical_prefixes)
        accum_classes.extend(accumulation.classify(mathematical_prefixes, low, high))
        pre_activation.append(event["pre_activation"])
        quantization = event.get("quantization")
        if isinstance(quantization, Mapping):
            quantization_classes.extend(map(str, quantization.get("classes", [])))
        numeric_stage_events.append(
            {
                "coordinate": event["coordinate"],
                "product_terms": event["product_terms"],
                "mathematical_reduction_prefixes": event[
                    "mathematical_reduction_prefixes"
                ],
                "converted_reduction_prefixes": event["converted_reduction_prefixes"],
                "reduction_excursion": reduction_excursion,
                "reduction_boundary": reduction_boundary,
                "reduction_final": event["reduction_final"],
                "bias_excursion": event["bias_excursion"],
                "pre_activation": event["pre_activation"],
                "quantization": event.get("quantization"),
                "internal_dut_state_observed": False,
            }
        )

    result: dict[str, list[Any]] = {
        "dimensions": ["fixed"],
        "operand_values": [*a, *b],
        "accumulation": accum_classes,
        "numeric_stage_events": numeric_stage_events,
    }
    if bias:
        result["bias"] = list(bias)
    if has_relu:
        result["activation"] = [relu.input_region(value) for value in pre_activation]
    if has_quantization:
        result["quantization"] = quantization_classes
    formula_stage_names = [
        str(name)
        for name in resolved_order
        if post_operations.get(name, {}).get("kind") == "llm_defined"
    ]
    for stage_name in formula_stage_names:
        result[stage_name] = [
            event["formula_stages"][stage_name]["output"] for event in events
        ]
    return result
