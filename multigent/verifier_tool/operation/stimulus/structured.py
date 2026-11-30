"""Bounded constructors for fixed-shape structured arithmetic cases.

Every directed constructor is independently reclassified by the canonical
generator before use. Shape-dependent impossibilities are explicit, never hits.
"""

from __future__ import annotations

from multigent.verifier_tool.pool.operation_metadata.structured import profile_module


def stimulus_module(profile):
    if profile == "integer_block_matmul":
        from ..components.indexed_block_matmul import stimulus
        return stimulus
    return profile_module(profile)


def candidates(operation):
    return stimulus_module(operation["arithmetic"]["classifier_profile"]).candidates(operation)


def randomized_stimulus(operation, rng):
    return stimulus_module(operation["arithmetic"]["classifier_profile"]).randomized_stimulus(operation, rng)


def targeted_stimulus(operation, concept, bin_name):
    from .stimulus_generator import CanonicalStimulusGenerationError
    module=profile_module(operation["arithmetic"]["classifier_profile"])
    for stimulus in candidates(operation):
        evidence=module.classify(operation,stimulus)
        target="fixed" if concept=="dimensions" else bin_name
        if target in evidence.get(concept,[]): return stimulus
    # The profile constructors span the relevant geometry/row classes, not a
    # stochastic search. Keep a bounded, explicit status for unsupported witnesses.
    reason=getattr(module,"unreachable_reason",lambda *args: None)(operation,concept,bin_name)
    raise CanonicalStimulusGenerationError("unreachable" if reason else "generation_inconclusive", reason or "Bounded constructor did not establish a witness; no unreachability claim is made",
        operation_name=operation["operation_name"],concept=concept,bin_name=bin_name)


def discriminating_stimuli(operation):
    from random import Random
    from .stimulus_generator import evaluate_canonical_operation
    from multigent.verifier_tool.pool.operation_metadata.canonical import assemble_canonical_job, classify_operation_job
    result=[]
    vectors = stimulus_module(operation["arithmetic"]["classifier_profile"])
    for i in range(3):
        stimulus=randomized_stimulus(operation,Random(0xB10C+i))
        if hasattr(vectors, "discrimination_vector"):
            vectors.discrimination_vector(operation, stimulus, i)
        expected=evaluate_canonical_operation(operation,stimulus)
        job=assemble_canonical_job(operation,stimulus,expected,expected)
        result.append({"operation_name":operation["operation_name"],"kind":"directed",
                       "label":f"structured_index_sign_repeat_{i}","target":None,"stimulus":stimulus,
                       "expected":expected,"evidence":classify_operation_job(job)})
    return result
