"""Select dense MatMul concepts and compile their coverage predicates."""

from __future__ import annotations

from functools import partial
from typing import Any, Mapping

from .... import reduction_coverage as accumulation
from ....bin_specs import exact_bin, integer_value_bins, unique_predicates
from ....integer_arithmetic import integer_bounds as _integer_bounds
from ... import affine_quantize, bias_add, relu


def supported_concepts(operation: Mapping[str, Any]) -> set[str]:
    concepts = {"dimensions", "operand_values", "accumulation"}
    post_operations = (
        operation.get("arithmetic", {}).get("post_operations", {}).values()
    )
    if any(item.get("kind") == "bias_add" for item in post_operations):
        concepts.add("bias")
    if any(item.get("kind") == "relu" for item in post_operations):
        concepts.add("activation")
    if any(item.get("kind") == "affine_quantize" for item in post_operations):
        concepts.add("quantization")
    return concepts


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
            if item.get("object_role")
            in {"left_operand_matrix", "right_operand_matrix"}
        ]
        if not operand_types:
            return None
        low = min(_integer_bounds(item)[0] for item in operand_types)
        high = max(_integer_bounds(item)[1] for item in operand_types)
        return integer_value_bins(concept, low, high, value_label="operand")
    if concept == "accumulation":
        return [bin_(name, name) for name in accumulation.BIN_NAMES]
    if concept == "bias":
        post_operations = (
            operation_metadata.get("arithmetic", {}).get("post_operations", {}).values()
        )
        bias_names = {
            str(item.get("data_object"))
            for item in post_operations
            if item.get("kind") == "bias_add"
        }
        bindings = [
            item
            for item in operation_metadata.get("inputs", [])
            if str(item.get("data_object")) in bias_names
        ]
        if len(bindings) != 1:
            return None
        return unique_predicates(bias_add.coverage_bins(bindings[0]["data_type"], bin_))
    if concept == "activation":
        return [bin_(name, region) for name, region, _ in relu.INPUT_BINS]
    if concept == "quantization":
        stages = [
            stage
            for stage in operation_metadata.get("arithmetic", {})
            .get("post_operations", {})
            .values()
            if stage.get("kind") == "affine_quantize"
        ]
        if len(stages) != 1:
            return None
        return [
            bin_(name, name) for name in affine_quantize.coverage_bin_names(stages[0])
        ]
    return None


def populate_starter_bins(family: dict[str, Any]) -> None:
    family["starter_bins"]["accumulation"] = list(accumulation.BIN_NAMES)
    stages = family["feature_groups"]["post_processing"]["optional_concepts"]
    stages["bias"]["starter_bins"] = list(bias_add.BIN_NAMES)
    stages["activation"]["starter_bins"] = [name for name, _, _ in relu.INPUT_BINS]
