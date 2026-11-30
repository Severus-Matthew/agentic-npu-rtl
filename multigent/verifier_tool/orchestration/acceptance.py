"""Separate executed correctness, coverage closure, and predicate quality."""
from collections.abc import Mapping
from typing import Any


def coverage_execution_blocked(coverage: Mapping[str, Any]) -> bool:
    """A missed bin is not an execution failure or proof of a bad predicate."""
    return bool(
        coverage.get('assertion_failures') or coverage.get('execution_failures')
        or set(coverage.get('missing_bins', [])) & {'runtime_report_missing', 'invalid_runtime_report'}
    )


def coverage_review_state(coverage: Mapping[str, Any]) -> dict[str, Any]:
    configured = coverage.get('status') != 'NOT_CONFIGURED'
    missing = list(coverage.get('missing_bins', []))
    return {
        'closure': 'NOT_CONFIGURED' if not configured else 'INCOMPLETE' if missing else 'COMPLETE',
        'predicate_quality': 'NOT_EVALUATED',
        'execution_blocked': coverage_execution_blocked(coverage),
        'missing_bins': missing,
        'gap_cause': 'REQUIRES_STIMULUS_VS_PREDICATE_REVIEW' if missing else None,
    }
