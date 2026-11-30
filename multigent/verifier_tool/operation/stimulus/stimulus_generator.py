"""Code-owned canonical stimulus generation for known operation families.

The generator works in canonical data-object space.  It deliberately does not
drive DUT signals: protocol serialization remains a separate adapter concern.
Every directed vector is evaluated by the code-owned golden model and then fed
back through the existing classifier before it is returned.
"""

from __future__ import annotations

from dataclasses import dataclass
from random import Random
from typing import Any, Mapping, Sequence

from ...pool.operation_metadata.canonical import (
    CanonicalOperationError,
    _integer_bounds,
    assemble_canonical_job,
    canonical_bins_for_concept,
    classify_operation_job,
    supported_code_owned_concepts,
)
from .._shared.attention_profiles import PROFILES as ATTENTION_PROFILES, profile_module as attention_profile
from ..components.matmul import stimulus as matmul_stimulus
from ..stimulus_support import (
    CanonicalStimulusGenerationError,
    StimulusModel,
    _base_stimulus,
    _generation_error,
)


@dataclass(frozen=True)
class _StructuredModel:
    operation: Mapping[str, Any]
    operation_name: str
    dimensions: Mapping[str, int]


def _select_operation(
    metadata: Mapping[str, Any], operation_name: str | None
) -> Mapping[str, Any]:
    if "operations" not in metadata:
        if operation_name not in {None, str(metadata.get("operation_name", ""))}:
            raise _generation_error(
                metadata,
                "metadata_missing",
                f"operation {operation_name!r} is not present",
            )
        return metadata
    operations = [
        item for item in metadata.get("operations", []) if isinstance(item, Mapping)
    ]
    if operation_name is None:
        if len(operations) != 1:
            raise CanonicalStimulusGenerationError(
                "metadata_missing",
                "operation_name is required when metadata contains zero or multiple operations",
            )
        return operations[0]
    matches = [
        item for item in operations if str(item.get("operation_name", "")) == operation_name
    ]
    if len(matches) != 1:
        raise CanonicalStimulusGenerationError(
            "metadata_missing",
            f"expected one operation named {operation_name!r}, found {len(matches)}",
            operation_name=operation_name,
        )
    return matches[0]


def _operation_model(
    operation: Mapping[str, Any],
) -> StimulusModel:
    profile = operation.get("arithmetic", {}).get("classifier_profile")
    from multigent.verifier_tool.pool.operation_metadata.structured import STRUCTURED_PROFILES, validate_structured_resolved
    if profile in STRUCTURED_PROFILES:
        validate_structured_resolved(operation)
        return _StructuredModel(operation, str(operation["operation_name"]), operation["dimensions"])
    if profile == "integer_matrix_multiply":
        return matmul_stimulus.build_model(operation)
    if profile in ATTENTION_PROFILES:
        return attention_profile(profile, "stimulus").build_model(operation)
    raise _generation_error(
        operation,
        "llm_extension_required",
        f"classifier profile {profile!r} has no code-owned stimulus generator",
    )


def evaluate_canonical_operation(
    operation_metadata: Mapping[str, Any],
    stimulus: Mapping[str, Any],
    *,
    operation_name: str | None = None,
) -> dict[str, list[int]]:
    """Evaluate a code-owned operation reference in canonical object order."""

    operation = _select_operation(operation_metadata, operation_name)
    model = _operation_model(operation)
    try:
        job = assemble_canonical_job(operation, stimulus, {}, {})
    except CanonicalOperationError as exc:
        raise _generation_error(
            model, "metadata_missing", f"stimulus does not form a canonical job: {exc}"
        ) from exc
    if job is None:
        raise _generation_error(model, "metadata_missing", "stimulus contains no operation input")
    if isinstance(model, _StructuredModel):
        from multigent.verifier_tool.pool.operation_metadata.structured import canonical_inputs, profile_module
        try:
            return profile_module(operation["arithmetic"]["classifier_profile"]).evaluate(operation, canonical_inputs(operation, stimulus))
        except (ValueError, ArithmeticError) as exc:
            raise _generation_error(model, "unsupported_known_feature", str(exc)) from exc
    profile = operation["arithmetic"]["classifier_profile"]
    if profile in ATTENTION_PROFILES:
        return attention_profile(profile, "stimulus").evaluate(model, job)
    assert isinstance(model, matmul_stimulus.MatMulModel)
    return matmul_stimulus.evaluate(model, job)


def _predicate_matches(value: Any, predicate: Mapping[str, Any]) -> bool:
    op = predicate.get("op")
    args = list(predicate.get("args", []))
    if op == "eq":
        return value == args[0]
    if op == "neq":
        return value != args[0]
    if op == "lt":
        return value < args[0]
    if op == "lte":
        return value <= args[0]
    if op == "gt":
        return value > args[0]
    if op == "gte":
        return value >= args[0]
    if op == "between":
        return args[0] <= value <= args[1]
    if op == "one_of":
        return value in args
    if op == "mod_eq":
        return value % args[0] == args[1]
    if op == "mod_ne":
        return value % args[0] != args[1]
    if op == "truthy":
        return bool(value)
    if op == "falsy":
        return not bool(value)
    raise ValueError(f"canonical stimulus generator cannot evaluate predicate {op!r}")


def _case(
    model: StimulusModel,
    concept: str,
    bin_name: str,
    stimulus: Mapping[str, Sequence[int]],
) -> dict[str, Any]:
    bins = canonical_bins_for_concept(model.operation, concept) or []
    matches = [item for item in bins if item.get("name") == bin_name]
    if len(matches) != 1:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "target is not a code-owned canonical bin",
            concept=concept,
            bin_name=bin_name,
        )
    concrete = {str(name): list(map(int, values)) for name, values in stimulus.items()}
    expected = evaluate_canonical_operation(model.operation, concrete)
    job = assemble_canonical_job(model.operation, concrete, expected, expected)
    assert job is not None
    evidence = classify_operation_job(job)
    values = evidence.get(concept, [])
    predicate = matches[0].get("predicate", {})
    if not any(_predicate_matches(value, predicate) for value in values):
        raise _generation_error(
            model,
            "generation_inconclusive",
            f"generated vector did not hit target; classifier evidence={values!r}",
            concept=concept,
            bin_name=bin_name,
        )
    return {
        "operation_name": model.operation_name,
        "kind": "directed",
        "label": f"canonical_{concept}_{bin_name}",
        "target": {"concept": concept, "bin": bin_name},
        "stimulus": concrete,
        "expected": expected,
        "evidence": evidence,
    }


def generate_solver_compiled_stimulus_for_bin(
    operation_metadata: Mapping[str, Any],
    concept: str,
    bin_spec: Mapping[str, Any],
    *,
    operation_name: str | None = None,
) -> dict[str, Any]:
    """Solve one Verifier-defined bin over a formula-stage golden trace.

    The Verifier owns ``bin_spec``.  The tool owns the symbolic GEMM pipeline,
    the compiled formula, canonical tensor construction, forward golden check,
    and final predicate confirmation.
    """

    operation = _select_operation(operation_metadata, operation_name)
    model = matmul_stimulus.build_model(operation)
    stimulus = matmul_stimulus.formula_stimulus(model, concept, bin_spec)
    predicate = bin_spec["predicate"]

    expected = evaluate_canonical_operation(operation, stimulus)
    job = assemble_canonical_job(operation, stimulus, expected, expected)
    assert job is not None
    evidence = classify_operation_job(job)
    values = evidence.get(str(concept), [])
    if not any(_predicate_matches(item, predicate) for item in values):
        raise _generation_error(
            model,
            "generation_inconclusive",
            f"solver witness failed forward classification; evidence={values!r}",
            concept=str(concept),
            bin_name=str(bin_spec.get("name", "")),
        )
    return {
        "operation_name": model.operation_name,
        "kind": "directed",
        "label": f"solver_{concept}_{bin_spec.get('name', 'bin')}",
        "target": {"concept": str(concept), "bin": str(bin_spec.get("name", ""))},
        "stimulus": stimulus,
        "expected": expected,
        "evidence": evidence,
        "solver_origin": "verifier_predicate_over_compiled_formula_stage",
    }


def generate_canonical_stimulus_for_bin(
    operation_metadata: Mapping[str, Any],
    concept: str,
    bin_name: str,
    *,
    operation_name: str | None = None,
) -> dict[str, Any]:
    """Generate and self-check one directed canonical vector for a target bin."""

    operation = _select_operation(operation_metadata, operation_name)
    model = _operation_model(operation)
    if canonical_bins_for_concept(operation, str(concept)) is None:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "target must be an implemented leaf concept, not a feature group",
            concept=str(concept),
            bin_name=str(bin_name),
        )
    try:
        profile = operation["arithmetic"]["classifier_profile"]
        if isinstance(model, _StructuredModel):
            from .structured import targeted_stimulus
            stimulus = targeted_stimulus(model.operation, str(concept), str(bin_name))
        elif isinstance(model, matmul_stimulus.MatMulModel):
            stimulus = matmul_stimulus.targeted_stimulus(
                model, str(concept), str(bin_name)
            )
        else:
            stimulus = attention_profile(profile, "stimulus").targeted_stimulus(
                model, str(concept), str(bin_name)
            )
        case = _case(model, str(concept), str(bin_name), stimulus)
        if profile in ATTENTION_PROFILES:
            case["solver_origin"] = attention_profile(profile, "stimulus").SOLVER_ORIGIN
        return case
    except CanonicalStimulusGenerationError as exc:
        if exc.concept and exc.bin_name:
            raise
        raise CanonicalStimulusGenerationError(
            exc.code,
            exc.reason,
            operation_name=model.operation_name,
            concept=str(concept),
            bin_name=str(bin_name),
        ) from exc


def generate_random_canonical_stimuli(
    operation_metadata: Mapping[str, Any],
    count: int,
    *,
    operation_name: str | None = None,
    seed: int = 0,
) -> list[dict[str, Any]]:
    """Generate reproducible randomized canonical jobs and golden results."""

    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ValueError("count must be a non-negative integer")
    operation = _select_operation(operation_metadata, operation_name)
    model = _operation_model(operation)
    rng = Random(seed)
    result: list[dict[str, Any]] = []
    for index in range(count):
        stimulus = _base_stimulus(model)
        if isinstance(model, _StructuredModel):
            from .structured import randomized_stimulus
            stimulus = randomized_stimulus(operation, rng)
        for binding in ([] if isinstance(model, _StructuredModel) else operation.get("inputs", [])):
            low, high = _integer_bounds(binding["data_type"])
            edge_values = tuple(dict.fromkeys((low, high, 0, -1, 1)))
            legal_edges = tuple(value for value in edge_values if low <= value <= high)
            values = stimulus[str(binding["data_object"])]
            for element in range(len(values)):
                values[element] = (
                    rng.choice(legal_edges)
                    if rng.random() < 0.35
                    else rng.randint(low, high)
                )
        expected = evaluate_canonical_operation(operation, stimulus)
        job = assemble_canonical_job(operation, stimulus, expected, expected)
        assert job is not None
        result.append(
            {
                "operation_name": model.operation_name,
                "kind": "randomized",
                "label": f"canonical_random_{index:04d}",
                "target": None,
                "stimulus": stimulus,
                "expected": expected,
                "evidence": classify_operation_job(job),
            }
        )
    return result


def generate_canonical_discriminating_stimuli(
    operation_metadata: Mapping[str, Any],
    *,
    operation_name: str | None = None,
) -> list[dict[str, Any]]:
    """Generate bounded G07 witnesses for indexing, sign, cancellation, and stale state."""

    operation = _select_operation(operation_metadata, operation_name)
    model = _operation_model(operation)
    if isinstance(model, _StructuredModel):
        from .structured import discriminating_stimuli
        return discriminating_stimuli(operation)

    def checked(label: str, stimulus: dict[str, list[int]], purpose: str) -> dict[str, Any]:
        expected = evaluate_canonical_operation(operation, stimulus)
        job = assemble_canonical_job(operation, stimulus, expected, expected)
        assert job is not None
        return {
            "operation_name": model.operation_name,
            "kind": "directed",
            "label": label,
            "target": None,
            "qualification_purpose": purpose,
            "stimulus": stimulus,
            "expected": expected,
            "evidence": classify_operation_job(job),
        }

    profile = operation["arithmetic"]["classifier_profile"]
    if profile in ATTENTION_PROFILES:
        return attention_profile(profile, "stimulus").discriminating_stimuli(model, checked)

    assert isinstance(model, matmul_stimulus.MatMulModel)
    return matmul_stimulus.discriminating_stimuli(model, checked)


def generate_canonical_stimulus_suite(
    operation_metadata: Mapping[str, Any],
    *,
    operation_name: str | None = None,
    concepts: Sequence[str] | None = None,
    randomized_count: int = 0,
    seed: int = 0,
) -> dict[str, Any]:
    """Return directed/randomized cases plus explicit per-bin exceptions."""

    operation = _select_operation(operation_metadata, operation_name)
    model = _operation_model(operation)
    supported = supported_code_owned_concepts({"operations": [operation]}).get(
        model.operation_name, set()
    )
    selected = sorted(supported if concepts is None else set(map(str, concepts)))
    directed: list[dict[str, Any]] = []
    exceptions: list[dict[str, str]] = []
    for concept in selected:
        bins = canonical_bins_for_concept(operation, concept)
        if bins is None:
            exceptions.append(
                _generation_error(
                    model,
                    "unsupported_known_feature",
                    "concept has no code-owned canonical bins",
                    concept=concept,
                ).as_dict()
            )
            continue
        for bin_spec in bins:
            bin_name = str(bin_spec["name"])
            try:
                directed.append(
                    generate_canonical_stimulus_for_bin(
                        operation, concept, bin_name
                    )
                )
            except CanonicalStimulusGenerationError as exc:
                exceptions.append(exc.as_dict())
    return {
        "schema_version": 1,
        "operation_name": model.operation_name,
        "directed": directed,
        "randomized": generate_random_canonical_stimuli(
            operation, randomized_count, seed=seed
        ),
        "qualification": generate_canonical_discriminating_stimuli(operation),
        "exceptions": exceptions,
    }


def reachable_canonical_bins_for_concept(
    operation_metadata: Mapping[str, Any], concept: str
) -> list[dict[str, Any]] | None:
    """Return only bins with a deterministic legal witness.

    Use :func:`canonical_bin_dispositions` when the reason for exclusion matters.
    Unresolved or unsupported bins are never silently included in a closure target.
    """

    dispositions = canonical_bin_dispositions(operation_metadata, concept)
    if dispositions is None:
        return None
    return [
        dict(item["bin"])
        for item in dispositions
        if item["status"] == "required_reachable"
    ]


def canonical_bin_dispositions(
    operation_metadata: Mapping[str, Any], concept: str
) -> list[dict[str, Any]] | None:
    """Resolve each known bin to a witness-backed or explicit blocking status."""

    bins = canonical_bins_for_concept(operation_metadata, concept)
    if bins is None:
        return None
    result: list[dict[str, Any]] = []
    for bin_spec in bins:
        try:
            witness = generate_canonical_stimulus_for_bin(
                operation_metadata, concept, str(bin_spec["name"])
            )
        except CanonicalStimulusGenerationError as exc:
            status = (
                "proven_unreachable" if exc.code == "unreachable" else exc.code
            )
            result.append(
                {
                    "bin": dict(bin_spec),
                    "status": status,
                    "reason": exc.reason,
                    "witness": None,
                }
            )
        else:
            result.append(
                {
                    "bin": dict(bin_spec),
                    "status": "required_reachable",
                    "reason": "deterministic constructor and classifier produced a legal witness",
                    "witness": {
                        "label": witness["label"],
                        "digest_input": witness["stimulus"],
                    },
                }
            )
    return result
