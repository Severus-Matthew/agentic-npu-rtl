"""Lightweight Z3 self-assessment format, not a solver/semantic proof gate.

The declaration lives in ordinary generated Python, so initial generation,
complete-source repair and local patches share one response format without
adding API schema fields. Parsing never imports or executes candidate code.
"""
from __future__ import annotations

import ast
from typing import Any, Mapping


DECLARATION = "Z3_ASSESSMENT"
STATUSES = frozenset({"implemented", "partial", "unsupported", "blocked"})
FEEDBACK = (
    "Implement Z3-based stimulus generation for representable targets. "
    "For parts you cannot model, provide the specific reason, supporting evidence "
    "and alternative validation; distinguish representation limits, missing "
    "contract semantics, UNSAT and UNKNOWN/timeout. Declare a module-level literal "
    "Z3_ASSESSMENT mapping from exact operation name to status, reason and evidence "
    "in a generated reference/*.py file. This declaration is a self-assessment, "
    "not proof of implementation or impossibility."
)


class Z3AssessmentError(ValueError):
    """A required declaration is absent or structurally incomplete."""


def required_z3_assessment_operations(context: Mapping[str, Any]) -> tuple[str, ...]:
    """Require reports for contract-declared LLM-owned numerical operations."""
    scope = context.get("verifier_generation_scope", {})
    if scope.get("domain") not in (None, "operation"):
        return ()
    architecture = context.get("frozen_architecture", {}).get("architecture_contract", {})
    if architecture.get("verification_scope", {}).get("operation_coverage_required") is False:
        return ()
    requested = {
        str(r.get("target", {}).get("name", ""))
        for r in architecture.get("verification_extensions", [])
        if isinstance(r, Mapping) and r.get("domain") == "operation"
        and r.get("target", {}).get("scope") == "operation"
    }
    return tuple(sorted({
        str(op["name"]) for op in architecture.get("operations", [])
        if isinstance(op, Mapping) and op.get("name") and (
            op.get("arithmetic", {}).get("classifier_profile") == "llm_extension"
            or op.get("coverage_family_source") == "novel"
            or op["name"] in requested
        )
    }))


def _error(detail: str) -> Z3AssessmentError:
    return Z3AssessmentError(f"Invalid Z3 assessment declaration: {detail}. {FEEDBACK}")


def validate_z3_assessment(
    result: Mapping[str, Any], context: Mapping[str, Any],
) -> dict[str, Any]:
    """Check only presence/literal shape, named status, reason and evidence.

    No keyword search for solver imports, no pattern proof of generated maths,
    no claim that nonempty evidence is correct. Runtime execution and independent
    semantic review remain separate. In particular fallback never waives a bin.
    """
    required = required_z3_assessment_operations(context)
    records: dict[str, dict[str, Any]] = {}
    origins: dict[str, str] = {}
    if required and result.get("status") == "VERIFICATION_READY":
        architecture = context["frozen_architecture"]["architecture_contract"]
        known = {str(op["name"]) for op in architecture.get("operations", [])
                 if isinstance(op, Mapping) and op.get("name")}
        for item in result.get("reference_files", []):
            source = str(item.get("content", ""))
            try:
                tree = ast.parse(source)
            except SyntaxError:
                # The ordinary Python validator owns general source diagnostics.
                continue
            for node in tree.body:
                targets = (node.targets if isinstance(node, ast.Assign)
                           else [node.target] if isinstance(node, ast.AnnAssign) else [])
                if not any(isinstance(t, ast.Name) and t.id == DECLARATION for t in targets):
                    continue
                try:
                    declaration = ast.literal_eval(node.value)
                except (ValueError, TypeError, SyntaxError) as exc:
                    raise _error("Z3_ASSESSMENT must be a literal dict, not a call/comprehension") from exc
                if not isinstance(declaration, dict):
                    raise _error("Z3_ASSESSMENT must map operation names to records")
                for operation, record in declaration.items():
                    if not isinstance(operation, str) or operation not in known:
                        raise _error(f"unknown operation {operation!r}; use exact frozen operation names")
                    if not isinstance(record, dict):
                        raise _error(f"{operation}: expected a status/reason/evidence record")
                    if any(not isinstance(record.get(k), str) or not record[k].strip()
                           for k in ("status", "reason", "evidence")):
                        raise _error(f"{operation}: status, reason and evidence must be nonempty strings")
                    if record["status"] not in STATUSES:
                        raise _error(f"{operation}: status must be one of {sorted(STATUSES)}")
                    normalized = {k: record[k] for k in ("status", "reason", "evidence")}
                    if operation in records and records[operation] != normalized:
                        raise _error(f"{operation}: conflicting declarations")
                    records[operation] = normalized
                    origins[operation] = str(item.get("path", ""))
        missing = sorted(set(required) - set(records))
        if missing:
            raise _error(f"missing Z3_ASSESSMENT entries for {missing}")
    return {
        "required_operations": list(required),
        "format_status": "ACCEPTED" if required and records else "NOT_REQUIRED",
        "basis": "llm_self_report_not_semantic_validation",
        "implementation_verified": False,
        "feasibility_verified": False,
        "declarations": [
            {"operation": op, **record, "source": origins[op], "requires_review": True}
            for op, record in sorted(records.items())
        ],
    }


def render_z3_assessment_guidance(context: Mapping[str, Any]) -> str:
    required = required_z3_assessment_operations(context)
    if not required:
        return ""
    return '''REQUIRED Z3 ASSESSMENT DECLARATION
----------------------------------
For these exact operations: ''' + repr(list(required)) + '''
In one generated reference/*.py file, include a module-level literal dict:

Z3_ASSESSMENT = {
    "<exact operation name>": {
        "status": "implemented",
        "reason": "Why the required arithmetic/targets can be represented",
        "evidence": "Actual model and stimulus file/functions, and available solve/replay evidence"
    }
}

Add an entry for EVERY operation listed above. Use only these status values:
- implemented: the requested Z3 modelling and stimulus path is implemented;
- partial: some targets use Z3; name both the supported and unsupported parts;
- unsupported: identify the specific representation limitation and evidence;
- blocked: needed contract facts are absent, or solving is still inconclusive.
Every entry needs nonempty reason AND evidence. For partial/unsupported/blocked,
include the affected stages/targets, attempted approach and result, and alternative
validation in that text. UNSAT is not an unsupported representation; UNKNOWN or
timeout is inconclusive, not a proof of impossibility. Do not invent successful
solver execution. A declaration does not waive stimulus/coverage obligations.
Only call a target implemented when its actual executed stimulus path uses the
solver witness and independent replay. A disconnected builder or constructive
Python generator is not partial Z3 use. Missing internal observation does not
alone block Z3 input generation; distinguish modelling from DUT observability.

Missing/malformed declarations produce deterministic correction feedback. This is
a format/completeness check, not an automatic verdict that your claim is true.
Keep this declaration in initial generation, complete-source repairs and local
patches. It is ordinary Python source, NOT a new response-schema field and NOT
a classifier parameter. Change it when the implementation or evidence changes.
'''
