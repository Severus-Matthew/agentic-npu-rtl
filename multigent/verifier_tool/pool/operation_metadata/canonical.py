"""Canonical jobs and code-owned classifiers for known operation families."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from multigent.verifier_tool.operation._shared.attention_profiles import (
    PROFILES as ATTENTION_PROFILES,
    feature_concepts as attention_feature_concepts,
    profile_module as attention_profile,
)
from multigent.verifier_tool.operation.components.qk_score.model import (
    integer_qk_score_events as integer_qk_score_events,
)
from multigent.verifier_tool.operation.components.fixed_point_scale.attention_profile.model import (
    fixed_point_attention_scale_events as fixed_point_attention_scale_events,
    integer_attention_scale_events as integer_attention_scale_events,
)
from multigent.verifier_tool.operation.components.binary_mask.attention_profile.model import (
    binary_attention_mask_events as binary_attention_mask_events,
    integer_attention_mask_events as integer_attention_mask_events,
)
from multigent.verifier_tool.operation.components.sparse_attention.model import (
    integer_sparse_attention_events as integer_sparse_attention_events,
)
from multigent.verifier_tool.operation.components.sparse_attention.normalization import (
    integer_attention_normalization_events as integer_attention_normalization_events,
)
from multigent.verifier_tool.operation.components.sparse_attention.value_trace import (
    integer_attention_value_events as integer_attention_value_events,
)
from multigent.verifier_tool.operation.errors import CanonicalOperationError
from multigent.verifier_tool.operation.job import (
    CanonicalOperationJob as CanonicalOperationJob,
    _binding_by_role as _binding_by_role,
    _dtype as _dtype,
    _flatten as _flatten,
    _lookup_payload as _lookup_payload,
    assemble_canonical_job as assemble_canonical_job,
)
from multigent.verifier_tool.operation.integer_arithmetic import (
    integer_bounds as _integer_bounds,
    reduction_trace as _reduction_trace,
    wrap_integer as _wrap,
)
from multigent.verifier_tool.operation.components.matmul.model import integer_matrix_multiply_events
from multigent.verifier_tool.operation.components.matmul import coverage as matmul_coverage


__all__ = [
    "CanonicalOperationError",
    "CanonicalOperationJob",
    "assemble_canonical_job",
    "canonical_bins_for_concept",
    "classify_checked_operations",
    "classify_operation_job",
    "integer_matrix_multiply_events",
    "solver_compiled_formula_concepts",
    "supported_code_owned_concepts",
    "integer_qk_score_events",
    "fixed_point_attention_scale_events",
    "integer_attention_scale_events",
    "binary_attention_mask_events",
    "integer_attention_mask_events",
    "integer_sparse_attention_events",
    "integer_attention_normalization_events",
    "integer_attention_value_events",
    "_binding_by_role",
    "_dtype",
    "_flatten",
    "_lookup_payload",
    "_integer_bounds",
    "_reduction_trace",
    "_wrap",
]


def supported_code_owned_concepts(metadata: Mapping[str, Any]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for operation in metadata.get("operations", []):
        if not isinstance(operation, Mapping):
            continue
        profile = operation.get("arithmetic", {}).get("classifier_profile")
        from .structured import STRUCTURED_PROFILES, profile_module
        if profile in STRUCTURED_PROFILES:
            result[str(operation.get("operation_name", ""))] = set(profile_module(profile).CONCEPTS)
            continue
        if profile == "integer_matrix_multiply":
            result[str(operation.get("operation_name", ""))] = matmul_coverage.supported_concepts(operation)
        elif profile in ATTENTION_PROFILES:
            result[str(operation.get("operation_name", ""))] = set(
                attention_feature_concepts(profile)
            )
    return result


def solver_compiled_formula_concepts(
    metadata: Mapping[str, Any],
) -> dict[str, set[str]]:
    """Formula-stage concepts sampled from the canonical golden trace.

    Their arithmetic observation is tool-owned, but their coverage bins and
    predicates are Verifier-owned.  Keeping this separate from
    :func:`supported_code_owned_concepts` prevents deterministic synthesis from
    inventing coverage intent for a new mathematical feature.
    """

    result: dict[str, set[str]] = {}
    for operation in metadata.get("operations", []):
        if not isinstance(operation, Mapping):
            continue
        stages = operation.get("arithmetic", {}).get("post_operations", {})
        if not isinstance(stages, Mapping):
            continue
        concepts = {
            str(name)
            for name, stage in stages.items()
            if isinstance(stage, Mapping) and stage.get("kind") == "llm_defined"
        }
        if concepts:
            result[str(operation.get("operation_name", ""))] = concepts
    return result


def classify_operation_job(job: CanonicalOperationJob) -> dict[str, list[Any]]:
    profile = job.metadata.get("arithmetic", {}).get("classifier_profile")
    from .structured import STRUCTURED_PROFILES, profile_module, canonical_inputs
    if profile in STRUCTURED_PROFILES:
        inputs = canonical_inputs(job.metadata, job.inputs)
        return profile_module(profile).classify(job.metadata, inputs)
    if profile == "integer_matrix_multiply":
        return matmul_coverage.classify(job)
    if profile in ATTENTION_PROFILES:
        return attention_profile(profile, "coverage").classify(job)
    return {}


def classify_checked_operations(
    metadata: Mapping[str, Any],
    operations: Sequence[str],
    stimulus: Mapping[str, Any],
    expected: Mapping[str, Any],
    observed: Mapping[str, Any],
) -> dict[str, dict[str, list[Any]]]:
    """Assemble and classify every complete known operation in one checked job."""

    by_name = {
        str(item.get("operation_name")): item
        for item in metadata.get("operations", [])
        if isinstance(item, Mapping)
    }
    result: dict[str, dict[str, list[Any]]] = {}
    for name in map(str, operations):
        operation_metadata = by_name.get(name)
        if operation_metadata is None:
            continue
        job = assemble_canonical_job(operation_metadata, stimulus, expected, observed)
        if job is not None:
            result[name] = classify_operation_job(job)
    return result


def canonical_bins_for_concept(
    operation_metadata: Mapping[str, Any], concept: str
) -> list[dict[str, Any]] | None:
    """Return code-owned semantic bins for supported operation concepts."""

    from .structured import STRUCTURED_PROFILES, profile_module
    profile = operation_metadata.get("arithmetic", {}).get("classifier_profile")
    if profile in STRUCTURED_PROFILES:
        names = profile_module(profile).CONCEPTS.get(concept)
        if names is None:
            return None
        return [{"name": name, "intent": f"Checked {concept} case: {name}.",
                 "predicate": {"op": "eq", "args": ["fixed" if concept == "dimensions" else name]}}
                for name in names]

    if profile in ATTENTION_PROFILES:
        return attention_profile(profile, "coverage").bins_for_concept(operation_metadata, concept)
    if profile == "integer_matrix_multiply":
        return matmul_coverage.bins_for_concept(operation_metadata, concept)
    return None
