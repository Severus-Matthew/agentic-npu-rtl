"""Canonical vectors and solver targets for attention_scale."""

from __future__ import annotations

from dataclasses import dataclass
from math import prod
from typing import Any, Callable, Mapping

import z3

from ....errors import CanonicalOperationError
from ....integer_arithmetic import integer_bounds as _integer_bounds
from ....job import CanonicalOperationJob, _binding_by_role
from ....stimulus_support import (
    _MAX_CANONICAL_ELEMENTS_PER_CASE,
    _base_stimulus,
    _generation_error,
    _shape,
    _z3_predicate,
    _z3_wrap,
)
from .coverage import bins_for_concept as canonical_bins_for_concept
from ..model import symbolic_scale
from .model import fixed_point_attention_scale_events


SOLVER_ORIGIN = "code_owned_predicate_over_symbolic_attention_scale_trace"


@dataclass(frozen=True)
class _AttentionScaleModel:
    operation: Mapping[str, Any]
    operation_name: str
    dimensions: Mapping[str, int]
    score: Mapping[str, Any]
    result: Mapping[str, Any]
    query_count: int
    key_count: int


def build_model(operation: Mapping[str, Any]) -> _AttentionScaleModel:
    profile = operation.get("arithmetic", {}).get("classifier_profile")
    if profile != "fixed_point_attention_scale":
        raise _generation_error(
            operation,
            "llm_extension_required",
            f"classifier profile {profile!r} has no attention-scale generator",
        )
    try:
        score = _binding_by_role(operation, "attention_score_matrix")
        result = _binding_by_role(operation, "scaled_attention_score_matrix")
        dimensions = {
            str(name): int(extent)
            for name, extent in operation.get("dimensions", {}).items()
            if isinstance(extent, int) and not isinstance(extent, bool)
        }
        score_shape = _shape(score, dimensions)
        result_shape = _shape(result, dimensions)
    except (CanonicalOperationError, KeyError, TypeError, ValueError) as exc:
        raise _generation_error(
            operation,
            "metadata_missing",
            f"incomplete attention-scale metadata: {exc}",
        ) from exc
    if len(score_shape) != 2 or result_shape != score_shape:
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "the code-owned attention-scale generator requires matching rank-2 score tensors",
        )
    if sum(map(prod, (score_shape, result_shape))) > _MAX_CANONICAL_ELEMENTS_PER_CASE:
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "canonical attention-scale tensor size exceeds the bounded generator limit",
        )
    if len(operation.get("inputs", [])) != 1 or len(operation.get("outputs", [])) != 1:
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "attention-scale operation has unmodeled input/output objects",
        )
    return _AttentionScaleModel(
        operation=operation,
        operation_name=str(operation["operation_name"]),
        dimensions=dimensions,
        score=score,
        result=result,
        query_count=score_shape[0],
        key_count=score_shape[1],
    )


def evaluate(
    model: _AttentionScaleModel, job: CanonicalOperationJob
) -> dict[str, list[int]]:
    operation = model.operation
    arithmetic = operation.get("arithmetic", {})
    events = fixed_point_attention_scale_events(
        job.inputs[str(model.score["data_object"])],
        query_count=model.query_count,
        key_count=model.key_count,
        scale_multiplier=int(arithmetic["scale_multiplier"]),
        scale_shift=int(arithmetic["scale_shift"]),
        rounding=str(arithmetic["rounding"]),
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
    model: _AttentionScaleModel, concept: str, bin_name: str
) -> dict[str, list[int]]:
    """Solve one fixed-point scale bin over a representative score element."""

    bins = canonical_bins_for_concept(model.operation, concept) or []
    matches = [item for item in bins if str(item.get("name", "")) == bin_name]
    if len(matches) != 1:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "target is not a code-owned attention-scale bin",
            concept=concept,
            bin_name=bin_name,
        )
    solver = z3.Solver()
    solver.set(timeout=10_000)
    low, high = _integer_bounds(model.score["data_type"])
    score = z3.Int("attention_scale_score")
    solver.add(score >= low, score <= high)
    arithmetic = model.operation.get("arithmetic", {})
    multiplier = int(arithmetic["scale_multiplier"])
    denominator = 1 << int(arithmetic["scale_shift"])
    product, shifted = symbolic_scale(score, multiplier, int(arithmetic["scale_shift"]))
    result_value: z3.ArithRef = shifted
    result_conversion = str(
        arithmetic.get("result_data_type", {}).get("conversion", "")
    )
    if result_conversion == "wrap_twos_complement":
        result_value = _z3_wrap(result_value, model.result["data_type"])
    elif result_conversion != "exact":
        raise _generation_error(
            model,
            "unsupported_known_feature",
            f"cannot symbolically compile attention-scale result conversion {result_conversion!r}",
            concept=concept,
            bin_name=bin_name,
        )

    if concept == "dimensions" and bin_name == "fixed_shape":
        solver.add(z3.BoolVal(True))
    elif concept == "score_values":
        predicate = matches[0].get("predicate")
        if not isinstance(predicate, Mapping):
            raise _generation_error(
                model,
                "metadata_missing",
                "score-value bin needs a declarative predicate",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(_z3_predicate(score, predicate))
    elif concept == "rounding":
        predicates = {
            "exact": product % denominator == 0,
            "positive_fraction_discarded": z3.And(
                score > 0, product % denominator != 0
            ),
            "negative_fraction_discarded": z3.And(
                score < 0, product % denominator != 0
            ),
        }
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown attention-scale rounding class",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    elif concept == "scaled_values":
        predicates = {
            "zero_scaled": result_value == 0,
            "positive_scaled": result_value > 0,
            "negative_scaled": result_value < 0,
        }
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown scaled-value class",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    elif concept == "attenuation":
        absolute_score = z3.If(score < 0, -score, score)
        absolute_result = z3.If(result_value < 0, -result_value, result_value)
        predicates = {
            "zero_preserved": z3.And(score == 0, result_value == 0),
            "magnitude_reduced": z3.And(score != 0, absolute_result < absolute_score),
        }
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown attenuation class",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    else:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "concept has no symbolic attention-scale target",
            concept=concept,
            bin_name=bin_name,
        )

    status = solver.check()
    if status == z3.unsat:
        raise _generation_error(
            model,
            "unreachable",
            "Z3 proved the attention-scale bin has no legal witness under the contract",
            concept=concept,
            bin_name=bin_name,
        )
    if status != z3.sat:
        raise _generation_error(
            model,
            "generation_inconclusive",
            "Z3 did not finish the attention-scale witness search",
            concept=concept,
            bin_name=bin_name,
        )
    witness = solver.model()
    stimulus = _base_stimulus(model)
    stimulus[str(model.score["data_object"])][0] = witness.eval(
        score, model_completion=True
    ).as_long()
    return stimulus


def discriminating_stimuli(
    model: _AttentionScaleModel,
    checked: Callable[[str, dict[str, list[int]], str], dict[str, Any]],
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    low, high = _integer_bounds(model.score["data_type"])
    denominator = 1 << int(model.operation.get("arithmetic", {})["scale_shift"])
    multiplier = int(model.operation.get("arithmetic", {})["scale_multiplier"])
    signed_edges = _base_stimulus(model)
    candidates = [low, high, 0, 1, -1]
    for value in range(1, min(denominator, 64)):
        if (value * multiplier) % denominator:
            candidates.extend([value, -value])
            break
    target = signed_edges[str(model.score["data_object"])]
    for index in range(len(target)):
        target[index] = candidates[index % len(candidates)]
    cases.append(
        checked(
            "canonical_attention_scale_signed_edges",
            signed_edges,
            "distinguish signed decode, coefficient, arithmetic shift, and coordinate ordering errors",
        )
    )
    exact_and_fractional = _base_stimulus(model)
    palette = [0, denominator, -denominator, 1, -1]
    target = exact_and_fractional[str(model.score["data_object"])]
    for index in range(len(target)):
        value = palette[index % len(palette)]
        target[index] = min(max(value, low), high)
    cases.append(
        checked(
            "canonical_attention_scale_exact_and_fractional",
            exact_and_fractional,
            "distinguish exact products from positive and negative discarded fractions",
        )
    )
    cases.append(
        checked(
            "canonical_attention_scale_zero_after_nonzero",
            _base_stimulus(model),
            "run after nonzero scale traffic to expose stale output state",
        )
    )
    return cases
