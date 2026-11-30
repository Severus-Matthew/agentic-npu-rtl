"""Canonical vectors and solver targets for sparse_attention."""

from __future__ import annotations

from dataclasses import dataclass
from math import prod
from typing import Any, Callable, Mapping

import z3

from ...errors import CanonicalOperationError
from ...integer_arithmetic import integer_bounds as _integer_bounds
from ...job import CanonicalOperationJob, _binding_by_role, _dtype
from ...stimulus_support import (
    _MAX_CANONICAL_ELEMENTS_PER_CASE,
    _base_stimulus,
    _generation_error,
    _shape,
    _z3_predicate,
)
from .coverage import bins_for_concept as canonical_bins_for_concept
from .model import integer_sparse_attention_events
from .symbolic import symbolic_sparse_attention_row


SOLVER_ORIGIN = "code_owned_predicate_over_symbolic_sparse_attention_trace"


@dataclass(frozen=True)
class _SparseAttentionModel:
    operation: Mapping[str, Any]
    operation_name: str
    dimensions: Mapping[str, int]
    query: Mapping[str, Any]
    key: Mapping[str, Any]
    value: Mapping[str, Any]
    mask: Mapping[str, Any]
    result: Mapping[str, Any]
    score_accumulator_dtype: Mapping[str, Any]
    output_accumulator_dtype: Mapping[str, Any]
    query_count: int
    key_count: int
    feature_count: int
    value_count: int


def build_model(
    operation: Mapping[str, Any],
) -> _SparseAttentionModel:
    profile = operation.get("arithmetic", {}).get("classifier_profile")
    if profile != "integer_sparse_attention":
        raise _generation_error(
            operation,
            "llm_extension_required",
            f"classifier profile {profile!r} has no sparse-attention generator",
        )
    try:
        query = _binding_by_role(operation, "query_matrix")
        key = _binding_by_role(operation, "key_matrix")
        value = _binding_by_role(operation, "value_matrix")
        mask = _binding_by_role(operation, "attention_mask")
        result = _binding_by_role(operation, "attention_result")
        dimensions = {
            str(name): int(extent)
            for name, extent in operation.get("dimensions", {}).items()
            if isinstance(extent, int) and not isinstance(extent, bool)
        }
        query_shape = _shape(query, dimensions)
        key_shape = _shape(key, dimensions)
        value_shape = _shape(value, dimensions)
        mask_shape = _shape(mask, dimensions)
        result_shape = _shape(result, dimensions)
        arithmetic = operation.get("arithmetic", {})
        score_accumulator = _dtype(
            operation, str(arithmetic["score_accumulator_data_type"])
        )
        output_accumulator = _dtype(
            operation, str(arithmetic["output_accumulator_data_type"])
        )
    except (CanonicalOperationError, KeyError, TypeError, ValueError) as exc:
        raise _generation_error(
            operation,
            "metadata_missing",
            f"incomplete sparse-attention metadata: {exc}",
        ) from exc
    if any(
        len(shape) != 2
        for shape in (query_shape, key_shape, value_shape, mask_shape, result_shape)
    ):
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "the code-owned sparse-attention generator supports rank-2 tensors only",
        )
    query_count, feature_count = query_shape
    key_count, key_features = key_shape
    value_keys, value_count = value_shape
    if (
        feature_count != key_features
        or key_count != value_keys
        or mask_shape != (query_count, key_count)
        or result_shape != (query_count, value_count)
    ):
        raise _generation_error(
            operation,
            "metadata_missing",
            "sparse-attention Q/K/V/mask/result shapes do not agree",
        )
    if (
        sum(map(prod, (query_shape, key_shape, value_shape, mask_shape, result_shape)))
        > _MAX_CANONICAL_ELEMENTS_PER_CASE
    ):
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "canonical sparse-attention tensor size exceeds the bounded generator limit",
        )
    known_inputs = {
        str(query["data_object"]),
        str(key["data_object"]),
        str(value["data_object"]),
        str(mask["data_object"]),
    }
    unknown_inputs = sorted(
        str(item.get("data_object", ""))
        for item in operation.get("inputs", [])
        if str(item.get("data_object", "")) not in known_inputs
    )
    unknown_outputs = sorted(
        str(item.get("data_object", ""))
        for item in operation.get("outputs", [])
        if str(item.get("data_object", "")) != str(result["data_object"])
    )
    if unknown_inputs or unknown_outputs:
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            f"unmodeled sparse-attention objects inputs={unknown_inputs}, outputs={unknown_outputs}",
        )
    return _SparseAttentionModel(
        operation=operation,
        operation_name=str(operation["operation_name"]),
        dimensions=dimensions,
        query=query,
        key=key,
        value=value,
        mask=mask,
        result=result,
        score_accumulator_dtype=score_accumulator,
        output_accumulator_dtype=output_accumulator,
        query_count=query_count,
        key_count=key_count,
        feature_count=feature_count,
        value_count=value_count,
    )


def evaluate(
    model: _SparseAttentionModel, job: CanonicalOperationJob
) -> dict[str, list[int]]:
    operation = model.operation
    arithmetic = operation.get("arithmetic", {})
    try:
        events = integer_sparse_attention_events(
            job.inputs[str(model.query["data_object"])],
            job.inputs[str(model.key["data_object"])],
            job.inputs[str(model.value["data_object"])],
            job.inputs[str(model.mask["data_object"])],
            query_count=model.query_count,
            key_count=model.key_count,
            feature_count=model.feature_count,
            value_count=model.value_count,
            score_accumulator_dtype=model.score_accumulator_dtype,
            score_reduction_conversion=str(arithmetic["score_reduction_conversion"]),
            scaling=str(arithmetic["scaling"]),
            mask_mode=str(arithmetic["mask_mode"]),
            normalization=str(arithmetic["normalization"]),
            output_accumulator_dtype=model.output_accumulator_dtype,
            output_reduction_conversion=str(arithmetic["output_reduction_conversion"]),
            result_dtype=model.result["data_type"],
            result_conversion=str(
                arithmetic.get("result_data_type", {}).get("conversion", "exact")
            ),
        )
    except CanonicalOperationError as exc:
        raise _generation_error(model, "unsupported_known_feature", str(exc)) from exc
    return {
        str(model.result["data_object"]): [
            int(event["result_value"]) for event in events
        ]
    }


def targeted_stimulus(
    model: _SparseAttentionModel, concept: str, bin_name: str
) -> dict[str, list[int]]:
    """Solve a sparse-attention bin over the symbolic code-owned golden trace.

    Like the GEMM reduction solver, this models only one representative output
    coordinate.  Sparse-attention rows and value columns are semantically
    symmetric, so any witness for any coordinate can be renamed to row zero,
    column zero without weakening reachability.  All keys and all feature-axis
    terms for that coordinate remain symbolic; an ``unsat`` result therefore
    proves the bin unreachable rather than merely failing a hand-written
    candidate search.
    """

    bins = canonical_bins_for_concept(model.operation, concept) or []
    matches = [item for item in bins if str(item.get("name", "")) == bin_name]
    if len(matches) != 1:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "target is not a code-owned sparse-attention bin",
            concept=concept,
            bin_name=bin_name,
        )

    solver = z3.Solver()
    solver.set(timeout=10_000)
    q_low, q_high = _integer_bounds(model.query["data_type"])
    k_low, k_high = _integer_bounds(model.key["data_type"])
    v_low, v_high = _integer_bounds(model.value["data_type"])
    query_vars = [z3.Int(f"sparse_q_{depth}") for depth in range(model.feature_count)]
    key_vars = [
        [
            z3.Int(f"sparse_k_{key_index}_{depth}")
            for depth in range(model.feature_count)
        ]
        for key_index in range(model.key_count)
    ]
    value_vars = [
        z3.Int(f"sparse_v_{key_index}") for key_index in range(model.key_count)
    ]
    mask_vars = [
        z3.Int(f"sparse_mask_{key_index}") for key_index in range(model.key_count)
    ]
    for item in query_vars:
        solver.add(item >= q_low, item <= q_high)
    for row in key_vars:
        for item in row:
            solver.add(item >= k_low, item <= k_high)
    for item in value_vars:
        solver.add(item >= v_low, item <= v_high)
    for item in mask_vars:
        solver.add(z3.Or(item == 0, item == 1))

    arithmetic = model.operation.get("arithmetic", {})
    try:
        scores, weighted_terms, result_value = symbolic_sparse_attention_row(
            query_vars,
            key_vars,
            value_vars,
            mask_vars,
            score_accumulator_dtype=model.score_accumulator_dtype,
            score_reduction_conversion=str(
                arithmetic.get("score_reduction_conversion", "")
            ),
            output_accumulator_dtype=model.output_accumulator_dtype,
            output_reduction_conversion=str(
                arithmetic.get("output_reduction_conversion", "")
            ),
            result_dtype=model.result["data_type"],
            result_conversion=str(
                arithmetic.get("result_data_type", {}).get("conversion", "")
            ),
            scaling=str(arithmetic["scaling"]),
            normalization=str(arithmetic["normalization"]),
            score_initial=int(arithmetic.get("score_accumulator_initialization", 0)),
            output_initial=int(arithmetic.get("output_accumulator_initialization", 0)),
        )
    except CanonicalOperationError as exc:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            str(exc),
            concept=concept,
            bin_name=bin_name,
        ) from exc

    if concept == "dimensions" and bin_name == "fixed_shape":
        solver.add(z3.BoolVal(True))
    elif concept == "operand_values":
        predicate = matches[0].get("predicate")
        if not isinstance(predicate, Mapping):
            raise _generation_error(
                model,
                "metadata_missing",
                "operand bin needs a declarative predicate",
                concept=concept,
                bin_name=bin_name,
            )
        all_operands = [
            *query_vars,
            *(item for row in key_vars for item in row),
            *value_vars,
        ]
        try:
            solver.add(
                z3.Or(*[_z3_predicate(item, predicate) for item in all_operands])
            )
        except (TypeError, ValueError) as exc:
            raise _generation_error(
                model,
                "metadata_missing",
                str(exc),
                concept=concept,
                bin_name=bin_name,
            ) from exc
    elif concept == "sparsity_patterns":
        active_count = z3.Sum(mask_vars)
        pattern_constraints = {
            "empty_row": active_count == 0,
            "singleton_row": active_count == 1,
            "partial_row": z3.And(active_count > 1, active_count < model.key_count),
            "dense_row": active_count == model.key_count,
        }
        if bin_name not in pattern_constraints:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown sparse mask pattern",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(pattern_constraints[bin_name])
    elif concept == "attention_scores":
        score_predicates = {
            "zero_score": lambda value: value == 0,
            "positive_score": lambda value: value > 0,
            "negative_score": lambda value: value < 0,
        }
        if bin_name not in score_predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown sparse attention score class",
                concept=concept,
                bin_name=bin_name,
            )
        predicate = score_predicates[bin_name]
        solver.add(
            z3.Or(
                *[
                    z3.And(mask_vars[index] == 1, predicate(scores[index]))
                    for index in range(model.key_count)
                ]
            )
        )
    elif concept == "stage_handoffs":
        handoff_constraints = {
            # Identity scale and normalization are explicit composition stages;
            # any legal job witnesses their producer/consumer boundaries.
            "qk_to_scale_forwarded": z3.BoolVal(True),
            "active_mask_preserved": z3.Or(*[item == 1 for item in mask_vars]),
            "inactive_mask_zeroed": z3.Or(
                *[
                    z3.And(mask_vars[index] == 0, scores[index] != 0)
                    for index in range(model.key_count)
                ]
            ),
            "normalization_bypass_forwarded": z3.BoolVal(True),
            "value_reduction_consumed": z3.Or(*[item != 0 for item in weighted_terms]),
        }
        if bin_name not in handoff_constraints:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown sparse-attention stage handoff",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(handoff_constraints[bin_name])
    elif concept == "output_values":
        output_predicates = {
            "zero_output": result_value == 0,
            "positive_output": result_value > 0,
            "negative_output": result_value < 0,
        }
        if bin_name not in output_predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown sparse attention output class",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(output_predicates[bin_name])
    else:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "concept has no symbolic sparse-attention target",
            concept=concept,
            bin_name=bin_name,
        )

    status = solver.check()
    if status == z3.unsat:
        raise _generation_error(
            model,
            "unreachable",
            "Z3 proved the sparse-attention bin has no legal witness under the contract",
            concept=concept,
            bin_name=bin_name,
        )
    if status != z3.sat:
        raise _generation_error(
            model,
            "generation_inconclusive",
            "Z3 did not finish the sparse-attention witness search",
            concept=concept,
            bin_name=bin_name,
        )

    witness = solver.model()
    stimulus = _base_stimulus(model)
    query_values = stimulus[str(model.query["data_object"])]
    key_values = stimulus[str(model.key["data_object"])]
    value_values = stimulus[str(model.value["data_object"])]
    mask_values = stimulus[str(model.mask["data_object"])]
    for depth, variable in enumerate(query_vars):
        query_values[depth] = witness.eval(variable, model_completion=True).as_long()
    for key_index, row in enumerate(key_vars):
        for depth, variable in enumerate(row):
            key_values[key_index * model.feature_count + depth] = witness.eval(
                variable, model_completion=True
            ).as_long()
        value_values[key_index * model.value_count] = witness.eval(
            value_vars[key_index], model_completion=True
        ).as_long()
        mask_values[key_index] = witness.eval(
            mask_vars[key_index], model_completion=True
        ).as_long()
    return stimulus


def discriminating_stimuli(
    model: _SparseAttentionModel,
    checked: Callable[[str, dict[str, list[int]], str], dict[str, Any]],
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    isolated = _base_stimulus(model)
    isolated[str(model.query["data_object"])][0] = 1
    isolated[str(model.key["data_object"])][0] = 1
    isolated[str(model.value["data_object"])][0] = 1
    isolated[str(model.mask["data_object"])][0] = 1
    if model.key_count >= 2:
        key_low, key_high = _integer_bounds(model.key["data_type"])
        value_low, value_high = _integer_bounds(model.value["data_type"])
        isolated[str(model.key["data_object"])][model.feature_count] = (
            5 if key_low <= 5 <= key_high else key_high
        )
        isolated[str(model.value["data_object"])][model.value_count] = (
            7 if value_low <= 7 <= value_high else value_high
        )
    cases.append(
        checked(
            "canonical_masked_nonzero_isolation",
            isolated,
            "distinguish masked-key leakage from correct zero contribution",
        )
    )
    asymmetric = _base_stimulus(model)
    for binding, stride in (
        (model.query, 2),
        (model.key, 3),
        (model.value, 2),
    ):
        low, high = _integer_bounds(binding["data_type"])
        palette = [item for item in (-1, 1, 2) if low <= item <= high]
        if not palette:
            palette = [low]
        target = asymmetric[str(binding["data_object"])]
        for index in range(len(target)):
            target[index] = palette[(index * stride + 1) % len(palette)]
    for row in range(model.query_count):
        asymmetric[str(model.mask["data_object"])][
            row * model.key_count + (row % model.key_count)
        ] = 1
    cases.append(
        checked(
            "canonical_sparse_attention_asymmetric",
            asymmetric,
            "distinguish Q/K transpose, mask-row, key-index, and V-coordinate errors",
        )
    )
    cases.append(
        checked(
            "canonical_sparse_attention_zero_after_nonzero",
            _base_stimulus(model),
            "run after nonzero attention to expose stale score/output state",
        )
    )
    return cases
