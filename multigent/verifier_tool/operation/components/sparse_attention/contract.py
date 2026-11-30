"""Compile and validate the declared sparse_attention arithmetic."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from ....pool.operation_metadata.arithmetic_metadata import (
    compile_operation_arithmetic,
)
from ...contract_types import ArithmeticMetadataError, _dtype, _named, _type_bounds


RESOLVED_FIELDS = frozenset(
    {
        "score_product_data_type",
        "score_accumulator_data_type",
        "score_accumulator_type",
        "score_reduction_dimensions",
        "score_reduction_order",
        "score_reduction_conversion",
        "scaling",
        "mask_mode",
        "normalization",
        "output_product_data_type",
        "output_accumulator_data_type",
        "output_accumulator_type",
        "output_reduction_dimensions",
        "output_reduction_order",
        "output_reduction_conversion",
        "result_data_type",
        "stage_order",
        "composition",
        "support_status",
    }
)


def compile_contract(
    operation: Mapping[str, Any],
    architecture: Mapping[str, Any],
    declaration: Mapping[str, Any],
) -> dict[str, Any]:
    """Compile the first exact code-owned sparse-attention profile.

    This intentionally composes the code-owned QK stage with explicit bypass
    scale/normalization stages and binary-mask/value stages:
    score[q,s] = sum_d Q[q,d] * K[s,d], followed by
    Y[q,v] = sum_s(mask[q,s] ? score[q,s] * V[s,v] : 0).
    Non-identity scaling, softmax, and top-k semantics are not guessed.
    """

    if operation.get("coverage_family") != "sparse_attention":
        raise ArithmeticMetadataError(
            "integer_sparse_attention requires family sparse_attention"
        )
    inputs = [
        _named(architecture.get("data_objects", []), str(name), "input data object")
        for name in operation.get("inputs", [])
    ]
    outputs = [
        _named(architecture.get("data_objects", []), str(name), "output data object")
        for name in operation.get("outputs", [])
    ]

    def role(items: list[Mapping[str, Any]], name: str) -> Mapping[str, Any]:
        matches = [item for item in items if item.get("role") == name]
        if len(matches) != 1:
            raise ArithmeticMetadataError(
                f"integer_sparse_attention needs exactly one object role {name!r}"
            )
        return matches[0]

    query = role(inputs, "query_matrix")
    key = role(inputs, "key_matrix")
    value = role(inputs, "value_matrix")
    mask = role(inputs, "attention_mask")
    output = role(outputs, "attention_result")
    qd, kd, vd, md, od = [
        list(item.get("dimensions", [])) for item in (query, key, value, mask, output)
    ]
    valid_shapes = (
        len(qd) == len(kd) == len(vd) == len(md) == len(od) == 2
        and qd[1] == kd[1]
        and kd[0] == vd[0]
        and md == [qd[0], kd[0]]
        and od == [qd[0], vd[1]]
    )
    if not valid_shapes:
        raise ArithmeticMetadataError(
            "integer_sparse_attention requires Q[Q,D], K[S,D], V[S,DV], "
            "mask[Q,S], result[Q,DV]"
        )
    if declaration["score_reduction_dimensions"] != [qd[1]]:
        raise ArithmeticMetadataError(
            "score_reduction_dimensions must name the shared Q/K feature axis"
        )
    if declaration["output_reduction_dimensions"] != [kd[0]]:
        raise ArithmeticMetadataError(
            "output_reduction_dimensions must name the K/V sequence axis"
        )

    extents: dict[str, int] = {}
    for name in set(qd + kd + vd + md + od):
        dimension = _named(architecture.get("dimensions", []), name, "dimension")
        if dimension.get("runtime_configurable"):
            raise ArithmeticMetadataError(
                "runtime-configurable sparse-attention shapes require llm_extension; "
                "this base profile uses a fixed elaborated shape"
            )
        low, high = dimension.get("minimum"), dimension.get("maximum")
        resolved = low if low == high else None
        if resolved is None:
            parameter = _named(
                architecture.get("parameters", []),
                str(dimension.get("bound_parameter", "")),
                "shape parameter",
            )
            try:
                resolved = int(str(parameter.get("default_value", "")), 0)
            except ValueError as exc:
                raise ArithmeticMetadataError(
                    f"dimension {name!r} needs an integer elaboration default"
                ) from exc
        if any(
            not isinstance(item, int) or isinstance(item, bool)
            for item in (resolved, low, high)
        ) or not 0 < int(low) <= int(resolved) <= int(high):
            raise ArithmeticMetadataError(
                f"dimension {name!r} needs a positive fixed shape within its declared bounds"
            )
        extents[name] = int(resolved)

    query_type = _dtype(architecture, str(query["data_type"]))
    key_type = _dtype(architecture, str(key["data_type"]))
    value_type = _dtype(architecture, str(value["data_type"]))
    mask_type = _dtype(architecture, str(mask["data_type"]))
    if mask_type["signed"] or mask_type["width_bits"] != 1:
        raise ArithmeticMetadataError(
            "binary_keep attention_mask requires an unsigned one-bit data type"
        )
    score_product = _dtype(architecture, declaration["score_product_data_type"])
    score_accumulator = _dtype(architecture, declaration["score_accumulator_data_type"])
    output_product = _dtype(architecture, declaration["output_product_data_type"])
    output_accumulator = _dtype(
        architecture, declaration["output_accumulator_data_type"]
    )
    result = _dtype(architecture, declaration["result_data_type"])

    q_low, q_high = _type_bounds(query_type)
    k_low, k_high = _type_bounds(key_type)
    score_terms = [a * b for a in (q_low, q_high) for b in (k_low, k_high)]
    score_product_low, score_product_high = _type_bounds(score_product)
    if min(score_terms) < score_product_low or max(score_terms) > score_product_high:
        raise ArithmeticMetadataError(
            "score_product_data_type must represent every exact Q*K product"
        )

    score_low = extents[qd[1]] * min(score_terms)
    score_high = extents[qd[1]] * max(score_terms)
    if (
        declaration["score_reduction_conversion"]
        == "wrap_twos_complement_after_each_add"
    ):
        score_low, score_high = _type_bounds(score_accumulator)
    v_low, v_high = _type_bounds(value_type)
    output_terms = [
        score * operand
        for score in (score_low, score_high)
        for operand in (v_low, v_high)
    ]
    output_product_low, output_product_high = _type_bounds(output_product)
    if (
        min(output_terms) < output_product_low
        or max(output_terms) > output_product_high
    ):
        raise ArithmeticMetadataError(
            "output_product_data_type must represent every exact score*V product"
        )
    if declaration["result_data_type"] != output["data_type"]:
        raise ArithmeticMetadataError(
            "result_data_type must match the declared attention result object"
        )
    if {item["name"] for item in inputs} != {
        query["name"],
        key["name"],
        value["name"],
        mask["name"],
    } or len(outputs) != 1:
        raise ArithmeticMetadataError(
            "integer_sparse_attention has unmodeled input/output objects; use llm_extension"
        )

    return {
        **deepcopy(dict(declaration)),
        "integer_evaluation": "unbounded_between_explicit_conversions",
        "score_product_data_type": {**score_product, "conversion": "exact"},
        "score_accumulator_type": score_accumulator,
        "output_product_data_type": {**output_product, "conversion": "exact"},
        "output_accumulator_type": output_accumulator,
        "result_data_type": {
            **result,
            "conversion": declaration["result_conversion"],
        },
        "stage_order": [
            "operand_decode",
            "qk_score",
            "scale",
            "mask",
            "normalization",
            "value_reduction",
            "result_conversion",
        ],
        "composition": [
            {
                "stage": "qk_score",
                "profile": "integer_qk_score",
                "mode": "raw_qk_transpose",
            },
            {"stage": "scale", "profile": "attention_scale", "mode": "none"},
            {"stage": "mask", "profile": "attention_mask", "mode": "binary_keep"},
            {
                "stage": "normalization",
                "profile": "attention_normalization",
                "mode": "none",
            },
            {
                "stage": "value_reduction",
                "profile": "attention_value",
                "mode": "integer_weighted_sum",
            },
        ],
        "metadata_origin": "explicit_contract",
        "support_status": "supported_composed_restricted_integer_sparse_attention",
    }


def validate_resolved(metadata: Mapping[str, Any], required: list[str]) -> None:
    arithmetic = metadata.get("arithmetic", {})
    absent = sorted(set(required) - set(arithmetic))
    if absent:
        raise ArithmeticMetadataError(
            f"integer_sparse_attention arithmetic metadata is missing {absent}"
        )
    types: dict[str, dict[str, Any]] = {}

    def add_type(spec: Any) -> str:
        if not isinstance(spec, Mapping) or not {"name", "width_bits", "signed"} <= set(
            spec
        ):
            raise ArithmeticMetadataError(
                "resolved sparse attention arithmetic needs complete declared data types"
            )
        item = {key: spec[key] for key in ("name", "width_bits", "signed")}
        if item["name"] in types and item != types[item["name"]]:
            raise ArithmeticMetadataError(
                f"Conflicting type declarations for {item['name']!r}"
            )
        types[item["name"]] = item
        return str(item["name"])

    compact = {name: deepcopy(arithmetic[name]) for name in required}
    compact["score_product_data_type"] = add_type(
        arithmetic.get("score_product_data_type")
    )
    score_accumulator_name = add_type(arithmetic.get("score_accumulator_type"))
    compact["output_product_data_type"] = add_type(
        arithmetic.get("output_product_data_type")
    )
    output_accumulator_name = add_type(arithmetic.get("output_accumulator_type"))
    compact["result_data_type"] = add_type(arithmetic.get("result_data_type"))
    if score_accumulator_name != arithmetic["score_accumulator_data_type"]:
        raise ArithmeticMetadataError(
            "score_accumulator_type must resolve score_accumulator_data_type"
        )
    if output_accumulator_name != arithmetic["output_accumulator_data_type"]:
        raise ArithmeticMetadataError(
            "output_accumulator_type must resolve output_accumulator_data_type"
        )
    objects = [
        {
            "name": binding["data_object"],
            "role": binding["object_role"],
            "data_type": add_type(binding.get("data_type")),
            "dimensions": list(binding["dimensions"]),
        }
        for binding in [*metadata.get("inputs", []), *metadata.get("outputs", [])]
    ]
    operation = {
        "coverage_family": metadata.get("family"),
        "arithmetic": compact,
        "inputs": [binding["data_object"] for binding in metadata.get("inputs", [])],
        "outputs": [binding["data_object"] for binding in metadata.get("outputs", [])],
    }
    rebuilt = compile_operation_arithmetic(
        operation,
        {
            "data_types": list(types.values()),
            "data_objects": objects,
            "dimensions": [
                {
                    "name": name,
                    "minimum": value,
                    "maximum": value,
                    "runtime_configurable": False,
                }
                for name, value in metadata.get("dimensions", {}).items()
            ],
        },
    )
    for field in (
        "stage_order",
        "integer_evaluation",
        "support_status",
        "metadata_origin",
        "score_product_data_type",
        "score_accumulator_type",
        "output_product_data_type",
        "output_accumulator_type",
        "result_data_type",
    ):
        if arithmetic.get(field) != rebuilt[field]:
            raise ArithmeticMetadataError(
                f"resolved sparse attention arithmetic.{field} disagrees with declared rules"
            )
