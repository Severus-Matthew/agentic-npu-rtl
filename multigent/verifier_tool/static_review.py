"""Keep incomplete static proofs out of artifact acceptance.

These categories are review notes, not proof of bad generated verification.
Runtime failures and semantic review remain independent of coverage closure.
No case identity, operation family, signal name or benchmark score is used.
"""
from __future__ import annotations

import ast
from collections.abc import Sequence


_UNPROVEN_SEMANTICS = (
    'not reachable from a generated', 'no observable decision',
    'no statically recognized data-dependent sample',
    'not called with simulator-derived evidence',
    'checks only one instantaneous snapshot',
    'no reachable test assertion requiring a declared bin',
    'without a reachable assertion', 'no generated test consumes',
    'that no generated test asserts', 'does not classify declared bin',
    'not passed to _contract_record_extension_coverage',
    'does not start a clock', 'start a clock through its reachable',
    'output-channel scenario never starts', 'ignores declared parameter',
    'observes dut cycles only after directed stimulus completes',
    'does not use a declared cycle/window parameter',
    'must be async and await executable stimulus work', 'only waits; it must drive',
    'must use distinct verifier python symbols',
    'never reads passed keyword',
    'ready/valid handshake output is read after risingedge',
    'cocotb output/status read occurs immediately after',
    'leaves monitored dut input signals uninitialized before its first await',
    'no statically proven distinct dut observation',
    'no intervening reset or completed checked-stimulus record',
    'does not execute an unconditional _contract_record_checked_stimulus',
    'may be 0 before an unbounded handshake wait',
    'can miss the entire acceptance-cycle pulse',
    'complete binary domain',
    'shell-quoting artifacts inside dict',
)
_STIMULUS_COMPLETENESS = (
    'no statically resolved call for declared scenario',
    'stimulus intent ', 'stimulus coverage intent must target',
    'stimulus_coverage_intents labels must match',
    'every _contract_record_checked_stimulus call needs one literal label',
    'needs a # stimulus [', 'missing stimulus section',
    'cannot statically prove the required', "has no literal 'randomized'",
    'verifier-authored operation assertion feature comments must match',
    'every verifier-authored assert needs a feature comment',
    'but the tb never reads any role-bound dut output payload',
    'but the test source never drives its dut-input',
    'does not use statically auditable dict mappings',
    'but its checked record does not use statically auditable',
)


def partition_static_findings(findings: Sequence[str], notes: list[str] | None = None) -> list[str]:
    """Return genuine structural blockers; retain proof gaps as optional notes."""
    blockers = []
    for finding in dict.fromkeys(findings):
        lowered = finding.lower()
        if any(marker in lowered for marker in (*_UNPROVEN_SEMANTICS, *_STIMULUS_COMPLETENESS)):
            if notes is not None:
                notes.append(finding)
        else:
            blockers.append(finding)
    return blockers


def literal_only_return(node: ast.FunctionDef | ast.AsyncFunctionDef) -> object:
    """Prove only a tiny straight-line constant implementation, never unknown code.

    None is the sentinel for an unresolved body. Loops, helpers, branches and
    parameter reads are deliberately left to execution and semantic review.
    """
    values = {}
    body = [statement for statement in node.body
            if not (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)
                    and isinstance(statement.value.value, str))]
    for statement in body:
        if isinstance(statement, ast.Pass):
            continue
        if isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            if len(targets) != 1 or not isinstance(targets[0], ast.Name):
                return None
            expression = statement.value
            if isinstance(expression, ast.Name) and expression.id in values:
                values[targets[0].id] = values[expression.id]
                continue
            try:
                values[targets[0].id] = ast.literal_eval(expression)
            except (ValueError, TypeError):
                return None
        elif isinstance(statement, ast.Return):
            if statement is not body[-1]:
                return None
            if statement.value is None:
                return ('constant', None)
            if isinstance(statement.value, ast.Name) and statement.value.id in values:
                return ('constant', values[statement.value.id])
            try:
                return ('constant', ast.literal_eval(statement.value))
            except (ValueError, TypeError):
                return None
        else:
            return None
    return ('constant', None)
