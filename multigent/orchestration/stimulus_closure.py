"""Bounded Verifier-owned simulation feedback for local verification.

This is a workflow policy, not a change to execution or semantic-quality verdicts.
No hit is inferred from a solver witness, and no failure is erased by a later run.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from multigent.intake.request_builder import WORKSPACE_ROOT, build_verification_context, refresh_verification_context
from multigent.verifier_tool import (
    HISTORY_FILE, execution_failure_feedback, rebuild_stimulus_history, verifier_stimulus_history_view,
)
from multigent.verifier_tool.generation import OPTIONS_KEY

REPORT_SENTINELS = {'runtime_report_missing', 'invalid_runtime_report'}
DEFAULT_STIMULUS_REPAIRS = 5


def closure_scope(state: Mapping[str, Any]) -> list[int]:
    # Verifier revisions deliberately do NOT reset this independent budget.
    return [int(state.get(k, 0)) for k in (
        'architecture_version', 'architecture_revision', 'repair_iteration', 'ppa_iteration')]


def closure_state(state: Mapping[str, Any]) -> dict[str, Any]:
    saved = state.get('stimulus_closure') or {}
    if saved.get('scope') == closure_scope(state):
        return deepcopy(dict(saved))
    return {'scope': closure_scope(state), 'attempts': 0, 'active': False,
            'runs': [], 'prior_failures': []}


def coverage_result(state: Mapping[str, Any]) -> dict[str, Any]:
    evidence = state.get('verification_evidence') or {}
    return dict((evidence.get('cocotb') or {}).get('functional_coverage') or {})


def has_measured_coverage_gap(state: Mapping[str, Any]) -> bool:
    missing = set(coverage_result(state).get('missing_bins', []))
    return bool(missing) and not bool(missing & REPORT_SENTINELS)


def closure_route(state: Mapping[str, Any]) -> str | None:
    """Route explicit Verifier feedback runs without changing the tool verdict."""
    if state.get('simulation_feedback_mode') != 'verifier':
        return None
    saved = closure_state(state)
    real_run = state.get('verification_status') in {
        'PASS', 'SIMULATION_FAILURE', 'SIMULATION_TIMEOUT', 'COVERAGE_FAILURE'}
    runtime_failure = (state.get('verification_status') in {'SIMULATION_FAILURE', 'SIMULATION_TIMEOUT'}
        and bool((state.get('verification_evidence') or {}).get('cocotb')))
    if runtime_failure or (real_run and has_measured_coverage_gap(state)):
        if int(saved['attempts']) < max(0, int(state.get('max_stimulus_repair_iterations', DEFAULT_STIMULUS_REPAIRS))):
            return 'stimulus_repair'
        return 'stimulus_closure_handoff'
    return None


def closure_retry_route(state: Mapping[str, Any]) -> str | None:
    """Count malformed/rejected patch attempts in the SAME five-attempt budget."""
    if state.get('simulation_feedback_mode') != 'verifier':
        return None
    saved = closure_state(state)
    if not saved.get('active'):
        return None
    maximum = max(0, int(state.get('max_stimulus_repair_iterations', DEFAULT_STIMULUS_REPAIRS)))
    return 'stimulus_repair' if saved['attempts'] < maximum else 'stimulus_closure_handoff'


def _save_run(saved, state):
    coverage = coverage_result(state)
    simulation = (state.get('verification_evidence') or {}).get('cocotb') or {}
    run = {'verification_status': state.get('verification_status'),
        'verifier_revision': int(state.get('verifier_revision', 0)),
        'coverage_percent': coverage.get('coverage_percent'),
        'missing_bins': deepcopy(coverage.get('missing_bins', [])),
        'results_xml': simulation.get('results_xml'), 'report_path': coverage.get('report_path')}
    if run not in saved['runs']:
        saved['runs'].append(run)
        if state.get('verification_status') not in {'PASS', 'TOOL_UNAVAILABLE'}:
            saved['prior_failures'].append({'run': run,
                'evidence': execution_failure_feedback(simulation)})
    return run


REACHABILITY_INSTRUCTION = """Review every unhit predicate against the frozen contract before targeting it.
Use Z3/OperationSolverDAG wherever the operation can be modeled. A solver-produced
legal witness confirmed by concrete replay establishes reachability: trust that
witness, preserve it, and investigate packing, accepted transfers, ordering,
reset/job association and observer sampling if simulation still misses. Do not
reinterpret a SAT witness as impossible because it missed in simulation. A solver
witness is NOT a measured DUT hit. SAT is relative to the encoded contract model;
a concrete model/contract discrepancy must be reported, not hidden. UNSAT in a
search_subset, timeout, unknown, or failed constructive search is not a proof that
the contract bin is unreachable. For non-solver cases, derive legal traffic from
the predicate and use the actual simulation feedback to refine timing and values.
Retain overlapping-bin classification policies; simultaneous conditions need not
all receive credit unless required by their definitions. Never fabricate hits,
weaken required semantics, delete required bins or change expected results merely
to match the DUT. Prefer stimulus changes first. If the frozen contract and actual
runtime evidence demonstrate a Verifier-owned coverage predicate, sampling binding,
observer, checker or golden-model defect, repair it too. Explain the defect, the
contract evidence, the correction and its validation in the patch explanation.
Do not preserve a known-broken checker merely because this is a stimulus repair.
When changing an output comparison, keep the actual qualified DUT payload
connected to the check and compute its expected result from accepted inputs.
Replay a passing trace and a trace with the same valid control/association but
an incorrect payload. The second trace must fail the numerical check. A
completion, address, mask, or Boolean summary does not replace that check.
Keep existing scenarios, including the failing trigger, in the full regression;
correct invalid stimulus if evidence shows it violates the interface contract.
Report unresolved reachability or an actual DUT/contract violation honestly.
Inside the active @contract_coverage test, call record_operation_solver_result(
operation_name, point_id, bin_name, actual_solver_result) from multigent.verifier_tool
to retain the actual OperationSolverDAG.generate() SolverTargetResult as evidence.
This records reachability only and never increments coverage hits.
"""


def stimulus_repair_node(state: Mapping[str, Any], *, context_factory=None,
                         workspace_root: Path | None = None) -> dict[str, Any]:
    from .artifacts import _missing_bin_definitions

    saved = closure_state(state)
    retry = bool(saved.get('active') and (state.get('verifier_status') == 'SEMANTIC_VALIDATION_FAILED'
        or state.get('verifier_review_status') == 'VERIFIER_REPAIR_REQUIRED'))
    root = Path(workspace_root) if workspace_root is not None else WORKSPACE_ROOT
    context = refresh_verification_context(state,
        context_factory=context_factory or build_verification_context)
    prior_context = state.get('verification_context') or {}
    if OPTIONS_KEY in prior_context:
        context[OPTIONS_KEY] = deepcopy(prior_context[OPTIONS_KEY])
    if retry:
        # Retry against the last accepted candidate, never persist a rejected draft.
        feedback = deepcopy(prior_context['coverage_closure_review'])
        baseline = deepcopy(prior_context.get('stimulus_first_baseline')
                            or prior_context.get('stimulus_only_baseline') or state['verifier_result'])
    else:
        coverage = coverage_result(state)
        baseline = deepcopy(state['verifier_result'])
        history = rebuild_stimulus_history(root / 'verification')
        feedback = {key: deepcopy(coverage.get(key, default)) for key, default in (
            ('missing_bins', []), ('covered_bins', []), ('bin_hits', {}),
            ('solver_reachability', []), ('operation_sampling', []))}
        feedback['missing_bin_definitions'] = _missing_bin_definitions(
            context, state, feedback['missing_bins'])
        feedback['stimulus_summary'] = verifier_stimulus_history_view(history,
            history_path=root / 'verification' / HISTORY_FILE)
        feedback['instruction'] = REACHABILITY_INSTRUCTION
        _save_run(saved, state)
    saved.update(attempts=int(saved['attempts']) + 1, active=True,
                 status='REPAIRING', last_missing_bins=deepcopy(feedback['missing_bins']))
    findings = [{'category': 'MISSING_STIMULUS' if feedback['missing_bins'] else 'RUNTIME_TESTBENCH_DIAGNOSIS',
        'requirement': 'Repair real traffic first; correct demonstrated Verifier defects and rerun the full regression',
        'evidence': f"Unhit required bins: {feedback['missing_bins']}; execution status: {state.get('verification_status')}",
        'recommended_change': REACHABILITY_INSTRUCTION}]
    context.update(coverage_closure_review=feedback, stimulus_first_baseline=baseline,
        deterministic_validation_review={'findings': findings,
            'previous_verifier_output': baseline, 'already_addressed_findings': [],
            'patch_validation_error': ((state.get('errors') or [None])[-1] or
                repr((state.get('verifier_review_result') or {}).get('findings', []))) if retry else None,
            'runtime_evidence': {'coverage': feedback,
                'simulation': execution_failure_feedback(
                    (state.get('verification_evidence') or {}).get('cocotb') or {})},
            'instruction': REACHABILITY_INSTRUCTION})
    return {'stimulus_closure': saved, 'verification_context': context,
            'verifier_revision': int(state.get('verifier_revision', 0)) + 1,
            'verifier_status': 'PENDING', 'verifier_review_status': 'PENDING',
            'verifier_review_result': None, 'verifier_review_hashes': {},
            'verification_status': 'PENDING', 'needs_regression': True,
            'history': [{'stage': 'stimulus_repair', 'status': 'STIMULUS_LOCAL_CORRECTION',
                         'attempt': saved['attempts'], 'missing_bins': feedback['missing_bins']}]}


def stimulus_closure_handoff_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """Record unresolved local feedback for the final report."""
    saved = closure_state(state)
    coverage = coverage_result(state)
    saved.update(active=False, handed_off=False, status='LOCAL_REVIEW_REQUIRED',
        last_missing_bins=deepcopy(coverage.get('missing_bins', saved.get('last_missing_bins', []))),
        latest_verification_status=state.get('verification_status'),
        patch_errors=list(state.get('errors', []))[-5:],
        verifier_reported_gaps=deepcopy((state.get('verifier_result') or {}).get('known_verification_gaps', [])),
        has_functional_failure_evidence=bool(saved.get('prior_failures')) or
            state.get('verification_status') in {'COMPILE_FAILURE', 'SIMULATION_FAILURE', 'SIMULATION_TIMEOUT'})
    return {'stimulus_closure': saved, 'status': 'COVERAGE_DIAGNOSIS_REQUIRED',
        # This label describes diagnostic work, NOT a functional RTL failure.
        'failure_class': state.get('failure_class') or 'UNKNOWN',
            'history': [{'stage': 'stimulus_closure', 'status': 'LOCAL_REVIEW_REQUIRED',
            'attempts': saved['attempts'], 'missing_bins': saved['last_missing_bins']}]}


def record_closure_run(state: Mapping[str, Any], update: Mapping[str, Any]) -> dict[str, Any]:
    """Annotate a real rerun without changing its authoritative execution result."""
    if state.get('simulation_feedback_mode') != 'verifier':
        return {}
    saved = closure_state(state)
    if not saved.get('active'):
        return {}
    merged = {**state, **update}
    run = _save_run(saved, merged)
    saved['last_missing_bins'] = run['missing_bins']
    if merged.get('verification_status') == 'PASS' and not run['missing_bins']:
        saved['status'] = 'COMPLETE'
        saved['active'] = False
        # The full rerun resolves execution, while the original failures remain
        # available for audit. This is not a semantic-quality qualification.
        saved['resolved_by_full_regression_revision'] = run['verifier_revision']
    return {'stimulus_closure': saved}
