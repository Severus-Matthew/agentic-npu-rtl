"""Compile and validate the declared attention_qk arithmetic."""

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
    """Compile raw integer ``Q*K^T`` score generation as an independent stage."""

    if operation.get("coverage_family") != "attention_qk":
        raise ArithmeticMetadataError("integer_qk_score requires family attention_qk")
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
                f"integer_qk_score needs exactly one object role {name!r}"
            )
        return matches[0]

    query = role(inputs, "query_matrix")
    key = role(inputs, "key_matrix")
    score = role(outputs, "attention_score_matrix")
    qd, kd, sd = [list(item.get("dimensions", [])) for item in (query, key, score)]
    if not (
        len(qd) == len(kd) == len(sd) == 2 and qd[1] == kd[1] and sd == [qd[0], kd[0]]
    ):
        raise ArithmeticMetadataError(
            "integer_qk_score requires Q[Q,D], K[S,D], score[Q,S]"
        )
    if declaration["score_reduction_dimensions"] != [qd[1]]:
        raise ArithmeticMetadataError(
            "score_reduction_dimensions must name the shared Q/K feature axis"
        )

    extents: dict[str, int] = {}
    for name in set(qd + kd + sd):
        dimension = _named(architecture.get("dimensions", []), name, "dimension")
        if dimension.get("runtime_configurable"):
            raise ArithmeticMetadataError(
                "runtime-configurable QK shapes require llm_extension; "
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
    product = _dtype(architecture, declaration["score_product_data_type"])
    accumulator = _dtype(architecture, declaration["score_accumulator_data_type"])
    result = _dtype(architecture, declaration["result_data_type"])
    q_low, q_high = _type_bounds(query_type)
    k_low, k_high = _type_bounds(key_type)
    terms = [a * b for a in (q_low, q_high) for b in (k_low, k_high)]
    product_low, product_high = _type_bounds(product)
    if min(terms) < product_low or max(terms) > product_high:
        raise ArithmeticMetadataError(
            "score_product_data_type must represent every exact Q*K product"
        )
    if declaration["result_data_type"] != score["data_type"]:
        raise ArithmeticMetadataError(
            "result_data_type must match the declared attention score object"
        )
    if {item["name"] for item in inputs} != {query["name"], key["name"]} or len(
        outputs
    ) != 1:
        raise ArithmeticMetadataError(
            "integer_qk_score has unmodeled input/output objects; use llm_extension"
        )

    return {
        **deepcopy(dict(declaration)),
        "integer_evaluation": "unbounded_between_explicit_conversions",
        "score_product_data_type": {**product, "conversion": "exact"},
        "score_accumulator_type": accumulator,
        "result_data_type": {
            **result,
            "conversion": declaration["result_conversion"],
        },
        "stage_order": [
            "operand_decode",
            "exact_query_key_product",
            "ordered_score_reduction_with_explicit_conversion",
            "result_conversion",
        ],
        "metadata_origin": "explicit_contract",
        "support_status": "supported_integer_qk_score",
    }


def validate_resolved(metadata: Mapping[str, Any], required: list[str]) -> None:
    arithmetic = metadata.get("arithmetic", {})
    absent = sorted(set(required) - set(arithmetic))
    if absent:
        raise ArithmeticMetadataError(
            f"integer_qk_score arithmetic metadata is missing {absent}"
        )
    types: dict[str, dict[str, Any]] = {}

    def add_type(spec: Any) -> str:
        if not isinstance(spec, Mapping) or not {"name", "width_bits", "signed"} <= set(
            spec
        ):
            raise ArithmeticMetadataError(
                "resolved QK arithmetic needs complete declared data types"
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
    accumulator_name = add_type(arithmetic.get("score_accumulator_type"))
    compact["result_data_type"] = add_type(arithmetic.get("result_data_type"))
    if accumulator_name != arithmetic["score_accumulator_data_type"]:
        raise ArithmeticMetadataError(
            "score_accumulator_type must resolve score_accumulator_data_type"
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
        "score_product_data_type",
        "score_accumulator_type",
        "result_data_type",
    ):
        if arithmetic.get(field) != rebuilt[field]:
            raise ArithmeticMetadataError(
                f"resolved QK arithmetic.{field} disagrees with declared rules"
            )
