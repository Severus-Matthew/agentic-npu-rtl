"""Compile and validate the declared attention_scale arithmetic."""

from __future__ import annotations

from copy import deepcopy
from math import isqrt
from typing import Any, Mapping

from .....pool.operation_metadata.arithmetic_metadata import (
    compile_operation_arithmetic,
)
from ....contract_types import ArithmeticMetadataError, _dtype, _named, _type_bounds


RESOLVED_FIELDS = frozenset(
    {
        "head_dimension",
        "head_dimension_value",
        "coefficient_derivation",
        "scale_multiplier",
        "scale_shift",
        "rounding",
        "product_data_type",
        "result_data_type",
        "stage_order",
        "support_status",
    }
)


def _rounded_inverse_sqrt_coefficient(dimension: int, shift: int) -> int:
    """Return round(2**shift/sqrt(dimension)) without floating-point drift."""

    numerator = 1 << shift
    # floor(numerator/sqrt(D)), followed by an exact comparison against the
    # half-integer threshold.  Positive exact ties select the larger integer,
    # matching ``int'(positive_real + 0.5)`` style RTL derivations.
    floor_value = isqrt((numerator * numerator) // dimension)
    if 4 * numerator * numerator >= dimension * (2 * floor_value + 1) ** 2:
        floor_value += 1
    return floor_value


def compile_contract(
    operation: Mapping[str, Any],
    architecture: Mapping[str, Any],
    declaration: Mapping[str, Any],
) -> dict[str, Any]:
    """Compile standalone signed score scaling by a fixed-point 1/sqrt(D)."""

    if operation.get("coverage_family") != "attention_scale":
        raise ArithmeticMetadataError(
            "fixed_point_attention_scale requires family attention_scale"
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
                f"fixed_point_attention_scale needs exactly one object role {name!r}"
            )
        return matches[0]

    score = role(inputs, "attention_score_matrix")
    result_object = role(outputs, "scaled_attention_score_matrix")
    score_dimensions = list(score.get("dimensions", []))
    result_dimensions = list(result_object.get("dimensions", []))
    if len(score_dimensions) != 2 or result_dimensions != score_dimensions:
        raise ArithmeticMetadataError(
            "fixed_point_attention_scale requires score[Q,S] and scaled_score[Q,S]"
        )
    if len(inputs) != 1 or len(outputs) != 1:
        raise ArithmeticMetadataError(
            "fixed_point_attention_scale has unmodeled input/output objects; use llm_extension"
        )

    dimension_name = str(declaration["head_dimension"])
    dimension = _named(
        architecture.get("dimensions", []), dimension_name, "head dimension"
    )
    if dimension.get("runtime_configurable"):
        raise ArithmeticMetadataError(
            "runtime-configurable attention scaling requires llm_extension; "
            "this base profile derives a fixed coefficient"
        )
    low, high = dimension.get("minimum"), dimension.get("maximum")
    resolved = low if low == high else None
    if resolved is None:
        parameter = _named(
            architecture.get("parameters", []),
            str(dimension.get("bound_parameter", "")),
            "head-dimension parameter",
        )
        try:
            resolved = int(str(parameter.get("default_value", "")), 0)
        except ValueError as exc:
            raise ArithmeticMetadataError(
                f"head dimension {dimension_name!r} needs an integer elaboration default"
            ) from exc
    if any(
        not isinstance(item, int) or isinstance(item, bool)
        for item in (resolved, low, high)
    ) or not 0 < int(low) <= int(resolved) <= int(high):
        raise ArithmeticMetadataError(
            f"head dimension {dimension_name!r} needs a positive fixed value"
        )

    shift = int(declaration["scale_shift"])
    expected_multiplier = _rounded_inverse_sqrt_coefficient(int(resolved), shift)
    if int(declaration["scale_multiplier"]) != expected_multiplier:
        raise ArithmeticMetadataError(
            "scale_multiplier must equal round(2^scale_shift/sqrt(head_dimension)); "
            f"expected {expected_multiplier} for D={resolved}, shift={shift}"
        )

    score_type = _dtype(architecture, str(score["data_type"]))
    product_type = _dtype(architecture, str(declaration["product_data_type"]))
    result_type = _dtype(architecture, str(declaration["result_data_type"]))
    if (
        not score_type["signed"]
        or not product_type["signed"]
        or not result_type["signed"]
    ):
        raise ArithmeticMetadataError(
            "fixed_point_attention_scale requires signed score, product, and result types"
        )
    score_low, score_high = _type_bounds(score_type)
    product_low, product_high = _type_bounds(product_type)
    multiplier = int(declaration["scale_multiplier"])
    exact_products = (score_low * multiplier, score_high * multiplier)
    if min(exact_products) < product_low or max(exact_products) > product_high:
        raise ArithmeticMetadataError(
            "product_data_type must represent every exact score*scale_multiplier product"
        )
    if declaration["result_data_type"] != result_object["data_type"]:
        raise ArithmeticMetadataError(
            "result_data_type must match the declared scaled attention score object"
        )
    if declaration["result_conversion"] == "exact":
        result_low, result_high = _type_bounds(result_type)
        denominator = 1 << shift
        scaled_bounds = (
            exact_products[0] // denominator,
            exact_products[1] // denominator,
        )
        if min(scaled_bounds) < result_low or max(scaled_bounds) > result_high:
            raise ArithmeticMetadataError(
                "exact result_data_type cannot represent every scaled score"
            )

    return {
        **deepcopy(dict(declaration)),
        "head_dimension_value": int(resolved),
        "integer_evaluation": "unbounded_between_explicit_conversions",
        "product_data_type": {**product_type, "conversion": "exact"},
        "result_data_type": {
            **result_type,
            "conversion": declaration["result_conversion"],
        },
        "stage_order": [
            "signed_score_decode",
            "exact_fixed_point_multiply",
            "arithmetic_floor_power_of_two_shift",
            "result_conversion",
        ],
        "metadata_origin": "explicit_contract",
        "support_status": "supported_fixed_point_attention_scale",
    }


def validate_resolved(metadata: Mapping[str, Any], required: list[str]) -> None:
    arithmetic = metadata.get("arithmetic", {})
    absent = sorted(set(required) - set(arithmetic))
    if absent:
        raise ArithmeticMetadataError(
            f"fixed_point_attention_scale arithmetic metadata is missing {absent}"
        )
    types: dict[str, dict[str, Any]] = {}

    def add_type(spec: Any) -> str:
        if not isinstance(spec, Mapping) or not {"name", "width_bits", "signed"} <= set(
            spec
        ):
            raise ArithmeticMetadataError(
                "resolved attention-scale arithmetic needs complete declared data types"
            )
        item = {key: spec[key] for key in ("name", "width_bits", "signed")}
        if item["name"] in types and item != types[item["name"]]:
            raise ArithmeticMetadataError(
                f"Conflicting type declarations for {item['name']!r}"
            )
        types[item["name"]] = item
        return str(item["name"])

    compact = {name: deepcopy(arithmetic[name]) for name in required}
    compact["product_data_type"] = add_type(arithmetic.get("product_data_type"))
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
    head_dimension = str(compact["head_dimension"])
    if head_dimension not in metadata.get("dimensions", {}):
        raise ArithmeticMetadataError(
            f"resolved attention scale is missing head dimension {head_dimension!r}"
        )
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
        "head_dimension_value",
        "product_data_type",
        "result_data_type",
    ):
        if arithmetic.get(field) != rebuilt[field]:
            raise ArithmeticMetadataError(
                f"resolved attention-scale arithmetic.{field} disagrees with declared rules"
            )
