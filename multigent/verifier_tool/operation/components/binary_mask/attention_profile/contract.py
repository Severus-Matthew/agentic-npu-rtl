"""Compile and validate the declared attention_mask arithmetic."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from .....pool.operation_metadata.arithmetic_metadata import (
    compile_operation_arithmetic,
)
from ....contract_types import ArithmeticMetadataError, _dtype, _named, _type_bounds


RESOLVED_FIELDS = frozenset(
    {
        "mask_mode",
        "result_data_type",
        "stage_order",
        "support_status",
    }
)


def compile_contract(
    operation: Mapping[str, Any],
    architecture: Mapping[str, Any],
    declaration: Mapping[str, Any],
) -> dict[str, Any]:
    """Compile a standalone binary-keep mask over scaled attention scores."""

    if operation.get("coverage_family") != "attention_mask":
        raise ArithmeticMetadataError(
            "binary_attention_mask requires family attention_mask"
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
                f"binary_attention_mask needs exactly one object role {name!r}"
            )
        return matches[0]

    score = role(inputs, "scaled_attention_score_matrix")
    mask = role(inputs, "attention_mask")
    result_object = role(outputs, "masked_attention_score_matrix")
    score_dimensions = list(score.get("dimensions", []))
    if (
        len(score_dimensions) != 2
        or list(mask.get("dimensions", [])) != score_dimensions
        or list(result_object.get("dimensions", [])) != score_dimensions
    ):
        raise ArithmeticMetadataError(
            "binary_attention_mask requires scaled_score[Q,S], mask[Q,S], and masked_score[Q,S]"
        )
    if len(inputs) != 2 or len(outputs) != 1:
        raise ArithmeticMetadataError(
            "binary_attention_mask has unmodeled input/output objects; use llm_extension"
        )
    for name in score_dimensions:
        dimension = _named(architecture.get("dimensions", []), name, "dimension")
        if dimension.get("runtime_configurable"):
            raise ArithmeticMetadataError(
                "runtime-configurable attention-mask shapes require llm_extension; "
                "this base profile uses a fixed elaborated shape"
            )

    score_type = _dtype(architecture, str(score["data_type"]))
    mask_type = _dtype(architecture, str(mask["data_type"]))
    result_type = _dtype(architecture, str(declaration["result_data_type"]))
    if not score_type["signed"] or not result_type["signed"]:
        raise ArithmeticMetadataError(
            "binary_attention_mask requires signed score and result types"
        )
    if mask_type["signed"] or int(mask_type["width_bits"]) != 1:
        raise ArithmeticMetadataError(
            "binary_attention_mask requires an unsigned one-bit attention mask"
        )
    if declaration["result_data_type"] != result_object["data_type"]:
        raise ArithmeticMetadataError(
            "result_data_type must match the declared masked attention score object"
        )
    if declaration["result_conversion"] == "exact":
        score_low, score_high = _type_bounds(score_type)
        result_low, result_high = _type_bounds(result_type)
        if score_low < result_low or score_high > result_high:
            raise ArithmeticMetadataError(
                "exact result_data_type must represent every preserved scaled score"
            )

    return {
        **deepcopy(dict(declaration)),
        "integer_evaluation": "unbounded_between_explicit_conversions",
        "result_data_type": {
            **result_type,
            "conversion": declaration["result_conversion"],
        },
        "stage_order": [
            "signed_scaled_score_decode",
            "binary_mask_decode",
            "conditional_preserve_or_zero",
            "result_conversion",
        ],
        "metadata_origin": "explicit_contract",
        "support_status": "supported_binary_attention_mask",
    }


def validate_resolved(metadata: Mapping[str, Any], required: list[str]) -> None:
    arithmetic = metadata.get("arithmetic", {})
    absent = sorted(set(required) - set(arithmetic))
    if absent:
        raise ArithmeticMetadataError(
            f"binary_attention_mask arithmetic metadata is missing {absent}"
        )
    types: dict[str, dict[str, Any]] = {}

    def add_type(spec: Any) -> str:
        if not isinstance(spec, Mapping) or not {"name", "width_bits", "signed"} <= set(
            spec
        ):
            raise ArithmeticMetadataError(
                "resolved attention-mask arithmetic needs complete declared data types"
            )
        item = {key: spec[key] for key in ("name", "width_bits", "signed")}
        if item["name"] in types and item != types[item["name"]]:
            raise ArithmeticMetadataError(
                f"Conflicting type declarations for {item['name']!r}"
            )
        types[item["name"]] = item
        return str(item["name"])

    compact = {name: deepcopy(arithmetic[name]) for name in required}
    compact["result_data_type"] = add_type(arithmetic.get("result_data_type"))
    objects = [
        {
            "name": binding["data_object"],
            "role": binding["object_role"],
            "data_type": add_type(binding.get("data_type")),
            "dimensions": list(binding["dimensions"]),
        }
        for binding in [*metadata.get("inputs", []), *metadata.get("outputs", [])]
    ]
    rebuilt = compile_operation_arithmetic(
        {
            "coverage_family": metadata.get("family"),
            "arithmetic": compact,
            "inputs": [item["data_object"] for item in metadata.get("inputs", [])],
            "outputs": [item["data_object"] for item in metadata.get("outputs", [])],
        },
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
        "result_data_type",
    ):
        if arithmetic.get(field) != rebuilt[field]:
            raise ArithmeticMetadataError(
                f"resolved attention-mask arithmetic.{field} disagrees with declared rules"
            )
