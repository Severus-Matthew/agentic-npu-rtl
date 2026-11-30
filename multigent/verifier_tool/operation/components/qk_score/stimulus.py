"""Canonical vectors and solver targets for attention_qk."""

from __future__ import annotations

from dataclasses import dataclass
from math import prod
from typing import Any, Callable, Mapping

import z3

from ... import reduction_coverage
from ...errors import CanonicalOperationError
from ...integer_arithmetic import integer_bounds as _integer_bounds
from ...job import CanonicalOperationJob, _binding_by_role, _dtype
from ...stimulus_support import (
    _MAX_CANONICAL_ELEMENTS_PER_CASE,
    _base_stimulus,
    _generation_error,
    _shape,
    _z3_predicate,
    _z3_wrap,
)
from .coverage import bins_for_concept as canonical_bins_for_concept
from .model import integer_qk_score_events, symbolic_qk_score


SOLVER_ORIGIN = "code_owned_predicate_over_symbolic_qk_score_trace"


@dataclass(frozen=True)
class _QKScoreModel:
    operation: Mapping[str, Any]
    operation_name: str
    dimensions: Mapping[str, int]
    query: Mapping[str, Any]
    key: Mapping[str, Any]
    result: Mapping[str, Any]
    score_accumulator_dtype: Mapping[str, Any]
    query_count: int
    key_count: int
    feature_count: int


def build_model(operation: Mapping[str, Any]) -> _QKScoreModel:
    profile = operation.get("arithmetic", {}).get("classifier_profile")
    if profile != "integer_qk_score":
        raise _generation_error(
            operation,
            "llm_extension_required",
            f"classifier profile {profile!r} has no QK-score generator",
        )
    try:
        query = _binding_by_role(operation, "query_matrix")
        key = _binding_by_role(operation, "key_matrix")
        result = _binding_by_role(operation, "attention_score_matrix")
        dimensions = {
            str(name): int(extent)
            for name, extent in operation.get("dimensions", {}).items()
            if isinstance(extent, int) and not isinstance(extent, bool)
        }
        query_shape = _shape(query, dimensions)
        key_shape = _shape(key, dimensions)
        result_shape = _shape(result, dimensions)
        accumulator = _dtype(
            operation,
            str(operation.get("arithmetic", {})["score_accumulator_data_type"]),
        )
    except (CanonicalOperationError, KeyError, TypeError, ValueError) as exc:
        raise _generation_error(
            operation, "metadata_missing", f"incomplete QK-score metadata: {exc}"
        ) from exc
    if any(len(shape) != 2 for shape in (query_shape, key_shape, result_shape)):
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "the code-owned QK-score generator supports rank-2 tensors only",
        )
    query_count, feature_count = query_shape
    key_count, key_features = key_shape
    if feature_count != key_features or result_shape != (query_count, key_count):
        raise _generation_error(
            operation, "metadata_missing", "QK-score Q/K/result shapes do not agree"
        )
    if (
        sum(map(prod, (query_shape, key_shape, result_shape)))
        > _MAX_CANONICAL_ELEMENTS_PER_CASE
    ):
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "canonical QK-score tensor size exceeds the bounded generator limit",
        )
    known_inputs = {str(query["data_object"]), str(key["data_object"])}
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
            f"unmodeled QK-score objects inputs={unknown_inputs}, outputs={unknown_outputs}",
        )
    return _QKScoreModel(
        operation=operation,
        operation_name=str(operation["operation_name"]),
        dimensions=dimensions,
        query=query,
        key=key,
        result=result,
        score_accumulator_dtype=accumulator,
        query_count=query_count,
        key_count=key_count,
        feature_count=feature_count,
    )


def evaluate(model: _QKScoreModel, job: CanonicalOperationJob) -> dict[str, list[int]]:
    operation = model.operation
    arithmetic = operation.get("arithmetic", {})
    events = integer_qk_score_events(
        job.inputs[str(model.query["data_object"])],
        job.inputs[str(model.key["data_object"])],
        query_count=model.query_count,
        key_count=model.key_count,
        feature_count=model.feature_count,
        score_accumulator_dtype=model.score_accumulator_dtype,
        score_reduction_conversion=str(arithmetic["score_reduction_conversion"]),
        result_dtype=model.result["data_type"],
        result_conversion=str(
            arithmetic.get("result_data_type", {}).get("conversion", "exact")
        ),
    )
    return {
        str(model.result["data_object"]): [
            int(event["result_value"]) for event in events
        ]
    }


def targeted_stimulus(
    model: _QKScoreModel, concept: str, bin_name: str
) -> dict[str, list[int]]:
    """Solve one QK score bin over a representative query/key coordinate."""

    bins = canonical_bins_for_concept(model.operation, concept) or []
    matches = [item for item in bins if str(item.get("name", "")) == bin_name]
    if len(matches) != 1:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "target is not a code-owned QK-score bin",
            concept=concept,
            bin_name=bin_name,
        )
    solver = z3.Solver()
    solver.set(timeout=10_000)
    q_low, q_high = _integer_bounds(model.query["data_type"])
    k_low, k_high = _integer_bounds(model.key["data_type"])
    query_vars = [z3.Int(f"qk_q_{depth}") for depth in range(model.feature_count)]
    key_vars = [z3.Int(f"qk_k_{depth}") for depth in range(model.feature_count)]
    for item in query_vars:
        solver.add(item >= q_low, item <= q_high)
    for item in key_vars:
        solver.add(item >= k_low, item <= k_high)

    arithmetic = model.operation.get("arithmetic", {})
    conversion = str(arithmetic.get("score_reduction_conversion", ""))
    try:
        score, mathematical_prefixes, _ = symbolic_qk_score(
            query_vars,
            key_vars,
            accumulator_dtype=model.score_accumulator_dtype,
            reduction_conversion=conversion,
            initial=int(arithmetic.get("score_accumulator_initialization", 0)),
        )
    except CanonicalOperationError as exc:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            f"cannot symbolically compile QK reduction conversion {conversion!r}",
            concept=concept,
            bin_name=bin_name,
        ) from exc
    result_value = score
    result_conversion = str(
        arithmetic.get("result_data_type", {}).get("conversion", "")
    )
    if result_conversion == "wrap_twos_complement":
        result_value = _z3_wrap(result_value, model.result["data_type"])
    elif result_conversion != "exact":
        raise _generation_error(
            model,
            "unsupported_known_feature",
            f"cannot symbolically compile QK result conversion {result_conversion!r}",
            concept=concept,
            bin_name=bin_name,
        )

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
        solver.add(
            z3.Or(
                *[_z3_predicate(item, predicate) for item in [*query_vars, *key_vars]]
            )
        )
    elif concept == "attention_scores":
        predicates = {
            "zero_score": result_value == 0,
            "positive_score": result_value > 0,
            "negative_score": result_value < 0,
        }
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown QK score class",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    elif concept == "accumulation":
        low, high = _integer_bounds(model.score_accumulator_dtype)
        terms = [q * k for q, k in zip(query_vars, key_vars)]
        mixed = z3.And(z3.Or(*[v > 0 for v in terms]), z3.Or(*[v < 0 for v in terms]))
        boundaries = reduction_coverage.boundary_conditions(
            mathematical_prefixes, low, high, any_of=lambda values: z3.Or(*values)
        )
        predicates = {
            "ordinary": z3.And(
                *[z3.And(item > low, item < high) for item in mathematical_prefixes]
            ),
            **boundaries,
            "cancellation": z3.And(mixed, z3.Sum(terms) == 0, result_value == 0),
            "mixed_sign_terms": mixed,
            "last_term_only": z3.And(
                terms[-1] != 0, result_value != 0, *[v == 0 for v in terms[:-1]]
            ),
        }
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown QK accumulation class",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    else:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "concept has no symbolic QK-score target",
            concept=concept,
            bin_name=bin_name,
        )

    status = solver.check()
    if status == z3.unsat:
        raise _generation_error(
            model,
            "unreachable",
            "Z3 proved the QK-score bin has no legal witness under the contract",
            concept=concept,
            bin_name=bin_name,
        )
    if status != z3.sat:
        raise _generation_error(
            model,
            "generation_inconclusive",
            "Z3 did not finish the QK-score witness search",
            concept=concept,
            bin_name=bin_name,
        )
    witness = solver.model()
    stimulus = _base_stimulus(model)
    query_values = stimulus[str(model.query["data_object"])]
    key_values = stimulus[str(model.key["data_object"])]
    for depth, variable in enumerate(query_vars):
        query_values[depth] = witness.eval(variable, model_completion=True).as_long()
    for depth, variable in enumerate(key_vars):
        key_values[depth] = witness.eval(variable, model_completion=True).as_long()
    return stimulus


def discriminating_stimuli(
    model: _QKScoreModel,
    checked: Callable[[str, dict[str, list[int]], str], dict[str, Any]],
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    one_hot = _base_stimulus(model)
    query_row = min(1, model.query_count - 1)
    key_row = min(1, model.key_count - 1)
    depth = min(1, model.feature_count - 1)
    q_low, q_high = _integer_bounds(model.query["data_type"])
    k_low, k_high = _integer_bounds(model.key["data_type"])
    q_value = 2 if q_low <= 2 <= q_high else 1
    k_value = 3 if k_low <= 3 <= k_high else 1
    one_hot[str(model.query["data_object"])][
        query_row * model.feature_count + depth
    ] = q_value
    one_hot[str(model.key["data_object"])][
        key_row * model.feature_count + depth
    ] = k_value
    cases.append(
        checked(
            "canonical_qk_one_hot_coordinate",
            one_hot,
            "distinguish query row, key row, feature index, transpose, and score ordering errors",
        )
    )
    asymmetric = _base_stimulus(model)
    q_palette = [item for item in (-3, -1, 1, 2) if q_low <= item <= q_high]
    k_palette = [item for item in (4, -2, 3, 1) if k_low <= item <= k_high]
    if not q_palette:
        q_palette = [q_low]
    if not k_palette:
        k_palette = [k_low]
    asymmetric[str(model.query["data_object"])] = [
        q_palette[index % len(q_palette)]
        for index in range(model.query_count * model.feature_count)
    ]
    asymmetric[str(model.key["data_object"])] = [
        k_palette[(index * 3 + 1) % len(k_palette)]
        for index in range(model.key_count * model.feature_count)
    ]
    cases.append(
        checked(
            "canonical_qk_asymmetric",
            asymmetric,
            "distinguish K-transpose, neighbor swap, signed product, and job association errors",
        )
    )
    if model.feature_count >= 2 and q_low <= 1 <= q_high and k_low <= -1 <= k_high:
        cancellation = _base_stimulus(model)
        cancellation[str(model.query["data_object"])][0:2] = [1, 1]
        cancellation[str(model.key["data_object"])][0:2] = [1, -1]
        cases.append(
            checked(
                "canonical_qk_exact_cancellation",
                cancellation,
                "distinguish signed QK reduction and exact cancellation",
            )
        )
    cases.append(
        checked(
            "canonical_qk_zero_after_nonzero",
            _base_stimulus(model),
            "run after nonzero QK to expose stale score state",
        )
    )
    return cases
