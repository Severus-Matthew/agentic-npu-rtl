"""Assemble checked operation jobs from declared object bindings."""

from __future__ import annotations

from dataclasses import dataclass
from math import prod
from typing import Any, Mapping

from .errors import CanonicalOperationError


@dataclass(frozen=True)
class CanonicalOperationJob:
    operation_name: str
    family: str
    dimensions: Mapping[str, int]
    inputs: Mapping[str, tuple[int, ...]]
    expected: Mapping[str, Any]
    observed: Mapping[str, Any]
    metadata: Mapping[str, Any]


def _flatten(value: Any, path: str) -> tuple[int, ...]:
    result: list[int] = []

    def visit(item: Any) -> None:
        if isinstance(item, (list, tuple)):
            for child in item:
                visit(child)
            return
        if isinstance(item, bool) or not isinstance(item, int):
            raise CanonicalOperationError(f"{path} must contain only integer elements")
        result.append(int(item))

    visit(value)
    return tuple(result)


def _lookup_payload(mapping: Mapping[str, Any], binding: Mapping[str, Any]) -> Any:
    exact = str(binding["data_object"])
    if exact in mapping:
        return mapping[exact]
    # Compatibility aliases are derived from declared object roles, not signal names.
    role = str(binding.get("object_role", ""))
    aliases = {
        "left_operand_matrix": ("a", "A"),
        "right_operand_matrix": ("b", "B"),
        "per_output_column_bias": ("bias",),
        "result_matrix": ("y", "Y"),
        "query_matrix": ("q", "Q"),
        "key_matrix": ("k", "K"),
        "value_matrix": ("v", "V"),
        "attention_mask": ("mask", "MASK"),
        "attention_score_matrix": ("score", "S", "scores"),
        "scaled_attention_score_matrix": ("scaled_score", "scaled_scores", "scaled_S"),
        "masked_attention_score_matrix": ("masked_score", "masked_scores", "masked_S"),
        "attention_result": ("y", "Y"),
    }.get(role, ())
    present = [name for name in aliases if name in mapping]
    if len(present) == 1:
        return mapping[present[0]]
    raise KeyError(exact)


def assemble_canonical_job(
    operation_metadata: Mapping[str, Any],
    stimulus: Mapping[str, Any],
    expected: Mapping[str, Any],
    observed: Mapping[str, Any],
) -> CanonicalOperationJob | None:
    """Assemble one complete functional job, or skip a protocol-only transaction."""

    inputs: dict[str, tuple[int, ...]] = {}
    found_any = False
    for binding in operation_metadata.get("inputs", []):
        try:
            raw = _lookup_payload(stimulus, binding)
        except KeyError:
            continue
        found_any = True
        values = _flatten(raw, str(binding["data_object"]))
        shape = [
            operation_metadata.get("dimensions", {}).get(name)
            for name in binding.get("dimensions", [])
        ]
        if all(isinstance(size, int) and size >= 0 for size in shape):
            required = prod(shape) if shape else 1
            if len(values) != required:
                raise CanonicalOperationError(
                    f"{binding['data_object']} accepted-value count {len(values)} != canonical shape {shape} ({required})"
                )
        inputs[str(binding["data_object"])] = values
    if not found_any:
        return None
    missing = [
        str(binding["data_object"])
        for binding in operation_metadata.get("inputs", [])
        if str(binding["data_object"]) not in inputs
    ]
    if missing:
        raise CanonicalOperationError(
            f"Functional job is missing accepted input data objects {missing}"
        )
    return CanonicalOperationJob(
        operation_name=str(operation_metadata["operation_name"]),
        family=str(operation_metadata["family"]),
        dimensions={
            str(key): int(value)
            for key, value in operation_metadata.get("dimensions", {}).items()
            if isinstance(value, int)
        },
        inputs=inputs,
        expected=expected,
        observed=observed,
        metadata=operation_metadata,
    )


def _binding_by_role(metadata: Mapping[str, Any], role: str) -> Mapping[str, Any]:
    bindings = [
        item
        for item in [*metadata.get("inputs", []), *metadata.get("outputs", [])]
        if item.get("object_role") == role
    ]
    if len(bindings) != 1:
        raise CanonicalOperationError(f"Expected one canonical object role {role!r}")
    return bindings[0]


def _dtype(metadata: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    arithmetic = metadata.get("arithmetic", {})
    for field in (
        "accumulator_type",
        "score_product_data_type",
        "score_accumulator_type",
        "output_product_data_type",
        "output_accumulator_type",
        "result_data_type",
    ):
        dtype = arithmetic.get(field, {})
        if isinstance(dtype, Mapping) and dtype.get("name") == name:
            return dtype
    for item in [*metadata.get("inputs", []), *metadata.get("outputs", [])]:
        dtype = item.get("data_type", {})
        if dtype.get("name") == name:
            return dtype
    raise CanonicalOperationError(f"Unknown canonical data type {name!r}")
