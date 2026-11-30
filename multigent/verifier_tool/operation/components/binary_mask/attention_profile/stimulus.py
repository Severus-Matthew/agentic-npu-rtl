"""Canonical vectors and solver targets for attention_mask."""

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
from ..model import symbolic_mask
from .model import binary_attention_mask_events


SOLVER_ORIGIN = "code_owned_predicate_over_symbolic_attention_mask_trace"


@dataclass(frozen=True)
class _AttentionMaskModel:
    operation: Mapping[str, Any]
    operation_name: str
    dimensions: Mapping[str, int]
    score: Mapping[str, Any]
    mask: Mapping[str, Any]
    result: Mapping[str, Any]
    query_count: int
    key_count: int


def build_model(operation: Mapping[str, Any]) -> _AttentionMaskModel:
    profile = operation.get("arithmetic", {}).get("classifier_profile")
    if profile != "binary_attention_mask":
        raise _generation_error(
            operation,
            "llm_extension_required",
            f"classifier profile {profile!r} has no attention-mask generator",
        )
    try:
        score = _binding_by_role(operation, "scaled_attention_score_matrix")
        mask = _binding_by_role(operation, "attention_mask")
        result = _binding_by_role(operation, "masked_attention_score_matrix")
        dimensions = {
            str(name): int(extent)
            for name, extent in operation.get("dimensions", {}).items()
            if isinstance(extent, int) and not isinstance(extent, bool)
        }
        score_shape = _shape(score, dimensions)
        mask_shape = _shape(mask, dimensions)
        result_shape = _shape(result, dimensions)
    except (CanonicalOperationError, KeyError, TypeError, ValueError) as exc:
        raise _generation_error(
            operation,
            "metadata_missing",
            f"incomplete attention-mask metadata: {exc}",
        ) from exc
    if (
        len(score_shape) != 2
        or mask_shape != score_shape
        or result_shape != score_shape
    ):
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "the code-owned attention-mask generator requires matching rank-2 score, mask, and result tensors",
        )
    if (
        sum(map(prod, (score_shape, mask_shape, result_shape)))
        > _MAX_CANONICAL_ELEMENTS_PER_CASE
    ):
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "canonical attention-mask tensor size exceeds the bounded generator limit",
        )
    if len(operation.get("inputs", [])) != 2 or len(operation.get("outputs", [])) != 1:
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "attention-mask operation has unmodeled input/output objects",
        )
    return _AttentionMaskModel(
        operation=operation,
        operation_name=str(operation["operation_name"]),
        dimensions=dimensions,
        score=score,
        mask=mask,
        result=result,
        query_count=score_shape[0],
        key_count=score_shape[1],
    )


def evaluate(
    model: _AttentionMaskModel, job: CanonicalOperationJob
) -> dict[str, list[int]]:
    operation = model.operation
    arithmetic = operation.get("arithmetic", {})
    try:
        events = binary_attention_mask_events(
            job.inputs[str(model.score["data_object"])],
            job.inputs[str(model.mask["data_object"])],
            query_count=model.query_count,
            key_count=model.key_count,
            mask_mode=str(arithmetic["mask_mode"]),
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
    model: _AttentionMaskModel, concept: str, bin_name: str
) -> dict[str, list[int]]:
    """Solve one binary mask bin over a representative Q row."""

    bins = canonical_bins_for_concept(model.operation, concept) or []
    matches = [item for item in bins if str(item.get("name", "")) == bin_name]
    if len(matches) != 1:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "target is not a code-owned attention-mask bin",
            concept=concept,
            bin_name=bin_name,
        )
    solver = z3.Solver()
    solver.set(timeout=10_000)
    low, high = _integer_bounds(model.score["data_type"])
    score = z3.Int("attention_mask_score")
    mask_vars = [
        z3.Int(f"attention_mask_bit_{index}") for index in range(model.key_count)
    ]
    solver.add(score >= low, score <= high)
    for variable in mask_vars:
        solver.add(variable >= 0, variable <= 1)
    masked = symbolic_mask(score, mask_vars[0])
    result_value: z3.ArithRef = masked
    result_conversion = str(
        model.operation.get("arithmetic", {})
        .get("result_data_type", {})
        .get("conversion", "")
    )
    if result_conversion == "wrap_twos_complement":
        result_value = _z3_wrap(result_value, model.result["data_type"])
    elif result_conversion != "exact":
        raise _generation_error(
            model,
            "unsupported_known_feature",
            f"cannot symbolically compile attention-mask result conversion {result_conversion!r}",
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
    elif concept == "mask_values":
        predicates = {"drop": mask_vars[0] == 0, "keep": mask_vars[0] == 1}
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown binary mask value",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    elif concept == "sparsity_patterns":
        active_count = z3.Sum(mask_vars)
        predicates = {
            "empty_row": active_count == 0,
            "singleton_row": active_count == 1,
            "partial_row": z3.And(active_count >= 2, active_count < model.key_count),
            "dense_row": active_count == model.key_count,
        }
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown attention-mask sparsity pattern",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    elif concept == "masked_values":
        predicates = {
            "zero_masked": result_value == 0,
            "positive_masked": result_value > 0,
            "negative_masked": result_value < 0,
        }
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown masked-score value class",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    elif concept == "mask_effects":
        predicates = {
            "active_score_preserved": z3.And(
                mask_vars[0] == 1, score != 0, result_value == score
            ),
            "inactive_nonzero_zeroed": z3.And(
                mask_vars[0] == 0, score != 0, result_value == 0
            ),
            "active_zero_preserved": z3.And(
                mask_vars[0] == 1, score == 0, result_value == 0
            ),
            "inactive_positive_zeroed": z3.And(
                mask_vars[0] == 0, score > 0, result_value == 0
            ),
            "inactive_negative_zeroed": z3.And(
                mask_vars[0] == 0, score < 0, result_value == 0
            ),
        }
        if bin_name not in predicates:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "unknown attention-mask effect",
                concept=concept,
                bin_name=bin_name,
            )
        solver.add(predicates[bin_name])
    else:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "concept has no symbolic attention-mask target",
            concept=concept,
            bin_name=bin_name,
        )

    status = solver.check()
    if status == z3.unsat:
        raise _generation_error(
            model,
            "unreachable",
            "Z3 proved the attention-mask bin has no legal witness under the contract",
            concept=concept,
            bin_name=bin_name,
        )
    if status != z3.sat:
        raise _generation_error(
            model,
            "generation_inconclusive",
            "Z3 did not finish the attention-mask witness search",
            concept=concept,
            bin_name=bin_name,
        )
    witness = solver.model()
    stimulus = _base_stimulus(model)
    stimulus[str(model.score["data_object"])][0] = witness.eval(
        score, model_completion=True
    ).as_long()
    mask_values = stimulus[str(model.mask["data_object"])]
    for index, variable in enumerate(mask_vars):
        mask_values[index] = witness.eval(variable, model_completion=True).as_long()
    return stimulus


def discriminating_stimuli(
    model: _AttentionMaskModel,
    checked: Callable[[str, dict[str, list[int]], str], dict[str, Any]],
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    low, high = _integer_bounds(model.score["data_type"])
    polarity = _base_stimulus(model)
    score_palette = [low, -3, 0, 5, high]
    score_values = polarity[str(model.score["data_object"])]
    mask_values = polarity[str(model.mask["data_object"])]
    for index in range(len(score_values)):
        score_values[index] = score_palette[index % len(score_palette)]
        mask_values[index] = index & 1
    cases.append(
        checked(
            "canonical_attention_mask_polarity_and_edges",
            polarity,
            "distinguish keep/drop polarity, signed extrema, coordinate alignment, and inactive nonzero leakage",
        )
    )
    row_patterns = _base_stimulus(model)
    pattern_scores = row_patterns[str(model.score["data_object"])]
    pattern_masks = row_patterns[str(model.mask["data_object"])]
    for index in range(len(pattern_scores)):
        pattern_scores[index] = index + 1
    if model.query_count >= 1:
        pattern_masks[0 : model.key_count] = [0] * model.key_count
    if model.query_count >= 2:
        start = model.key_count
        pattern_masks[start : start + model.key_count] = [1] * model.key_count
    cases.append(
        checked(
            "canonical_attention_mask_row_patterns",
            row_patterns,
            "distinguish mask row boundaries, empty-row zeroing, and dense-row preservation",
        )
    )
    cases.append(
        checked(
            "canonical_attention_mask_zero_after_nonzero",
            _base_stimulus(model),
            "run after nonzero mask traffic to expose stale score, mask, or output state",
        )
    )
    return cases
