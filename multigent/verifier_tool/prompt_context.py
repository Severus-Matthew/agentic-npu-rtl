"""Build task-only prompt views without changing frozen or executable artifacts."""

from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import PurePosixPath
import re
from typing import Any, Mapping

import yaml


_CONTEXT_FIELDS = frozenset({
    "user_request", "verification_policy", "frozen_architecture",
    "architect_operation_metadata", "execution_configuration", "provenance",
    "architect_resolution",
})
_PRIVATE_FIELDS = frozenset({
    "evaluation_scenario", "prepared_operation_execution", "prepared_external_replacement",
    "verifier_generation_options", "verifier_generation_scope", "verifier_domain_checkpoint",
    "preparation_review", "source_closure",
})
_EXPERIMENT_LANGUAGE = re.compile(
    r"\bbenchmark(?:s|ing)?\b|\bevaluator\b|\bheld[-_ ]?out\b|"
    r"\bablation\b|\bassisted[-_ ]development\b|"
    r"\bcalibration\b|\bscored operation\b|\bfault qualification\b|"
    r"\bRAG\b|\brag_enabled\b|\brag_component_references\b|"
    r"\bevaluation_scenario\b|\bprepared_(?:operation_execution|external_replacement)\b|"
    r"\bverifier_(?:generation_options|domain_checkpoint)\b",
    re.IGNORECASE,
)
_EVALUATOR_NOTE = re.compile(
    r"held[-_ ]?out|\bevaluator\b|\bcalibration\b|"
    r"\bfault qualification\b|\bLLM qualification\b|\bsource control PASS\b",
    re.IGNORECASE,
)


def assert_model_input_is_task_only(text: str) -> None:
    """Reject contaminated saved repairs too; never rewrite generated source."""
    match = _EXPERIMENT_LANGUAGE.search(text)
    if match:
        raise ValueError(f"Model input contains evaluation bookkeeping: {match.group(0)!r}")


def artifact_feedback_for_prompt(value: Any) -> Any:
    """Project storage locations in structured feedback, never generated source.

    Full paths stay in local reports. A basename is sufficient in a model prompt
    and cannot leak experiment directory labels through an incidental location.
    """
    if isinstance(value, Mapping):
        return {key: (PurePosixPath(item.replace('\\', '/')).name
            if key in {'path', 'history_path', 'report_path', 'results_xml', 'source_ledger'}
                and isinstance(item, str) else artifact_feedback_for_prompt(item))
            for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [artifact_feedback_for_prompt(item) for item in value]
    return deepcopy(value)


REPAIR_SOURCE_VIEW_GUIDANCE = """REPAIR SOURCE VIEW
The full prior files remain unchanged locally. In the supplied source view, blank
lines inside BEGIN/END CONTRACT-GENERATED markers replace only the code-owned
implementation. Original line numbers, boundary markers, all Verifier-owned code
and stimulus-intent annotations are preserved. generated_api lists actual injected
signatures and bound constant names; the authoring guide still defines which hooks
you may call. An omitted region is not an incomplete prior generation. Do not
restore it or use its blank lines as patch anchors. Anchor edits in visible source;
the preserved begin marker may still anchor an insertion before the generated block.
The runtime applies local patches to the complete original file, then runs the same
whole-artifact validation.
"""


SOURCE_COMPLETION_VIEW_GUIDANCE = """REPAIR SOURCE VIEW
The previous source excludes the tool-owned monitor, including its boundary
markers and body. generated_api lists the installed hooks available to the test.
Return the complete Verifier-owned source and its stimulus-intent annotations.
End the returned file after its last source line and close the JSON content
string. The runtime reinstalls the monitor.
"""


def repair_source_for_prompt(source: str, *, preserve_line_numbers: bool = True) -> dict[str, Any]:
    """Hide generated implementation without altering authored bytes/coordinates.

    This is a prompt-only view, never persisted or used as a patch baseline.
    Keep audit annotations: their stimulus-intent mapping is a Verifier decision.
    Ambiguous/malformed monitor markers remain visible for ordinary diagnosis.
    """
    from .orchestration.instrumentation import BEGIN_MARKER, END_MARKER

    lines = source.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == BEGIN_MARKER]
    ends = [i for i, line in enumerate(lines) if line.strip() == END_MARKER]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        return {"content": source}
    begin, end = starts[0], ends[0]
    hidden = "".join(lines[begin + 1:end])
    if not hidden:
        return {"content": source}
    api: dict[str, Any] = {"functions": [], "bound_constants": []}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        # Source completion may be repairing an authored syntax error. Do not
        # turn incomplete API extraction into a new acceptance gate.
        api["extraction_status"] = "source_has_syntax_error; use authoring guide"
    else:
        for node in tree.body:
            if not (begin + 1 < getattr(node, "lineno", 0) <= end):
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                signature = ("async " if isinstance(node, ast.AsyncFunctionDef) else "")
                signature += f"def {node.name}({ast.unparse(node.args)})"
                if node.returns is not None:
                    signature += " -> " + ast.unparse(node.returns)
                doc = ast.get_docstring(node) or ""
                api["functions"].append({"signature": signature,
                    "description": doc.splitlines()[0] if doc else ""})
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                api["bound_constants"].extend(target.id for target in targets
                    if isinstance(target, ast.Name) and target.id.startswith("CONTRACT_"))
    if preserve_line_numbers:
        # Local patch anchors refer to the complete original file.
        view = list(lines)
        for index in range(begin + 1, end):
            view[index] = "\r\n" if lines[index].endswith("\r\n") else "\n" if lines[index].endswith("\n") else ""
    else:
        # File replacement has no line-coordinate contract. Leave out the
        # monitor entirely so the model has no omitted-block padding to copy.
        view = lines[:begin] + lines[end + 1:]
    return {"content": "".join(view), "generated_api": api,
        "omitted_generated_region": {"first_line": begin + 2, "last_line": end,
                                     "characters": len(hidden)}}


def repair_runtime_evidence_for_prompt(
    evidence: Mapping[str, Any], *, coverage_feedback: Any = None,
    coverage_key: str | None = None,
) -> dict[str, Any]:
    """Reference an identical coverage payload once; retain distinct evidence."""
    projected = artifact_feedback_for_prompt(evidence)
    if (coverage_key is not None and "coverage" in projected
            and projected["coverage"] == coverage_feedback):
        del projected["coverage"]
        projected["coverage_feedback_ref"] = coverage_key
    return projected


def _project(value: Any, path: tuple[str, ...] = ()) -> Any:
    if isinstance(value, Mapping):
        if path and path[-1] == "source_boundary":
            # Preserve the actual public build/configuration conditions, not
            # checkout locations, revision audits or readiness verdicts.
            value = {k: v for k, v in value.items() if k not in {
                "target", "harness", "official_boundary", "binding_status", "revision",
                "source_id", "source_target", "source_revision", "sources_sha256",
                "checkout", "source_checkout", "compiler_audit_sha256", "path",
                "source_path", "harness_path", "status", "readiness",
            }}
        return {
            ("related_component_references" if k == "rag_component_references" else k):
                _project(v, (*path, str(k)))
            for k, v in value.items() if k not in _PRIVATE_FIELDS
        }
    if isinstance(value, (list, tuple)):
        return [
            _project(item, path) for item in value
            if not (isinstance(item, str) and path and path[-1] in {
                "verification", "forbidden_behavior", "fpga_handoff",
            } and _EVALUATOR_NOTE.search(item))
        ]
    if isinstance(value, str):
        if path[-2:] == ("design", "description") and (
            value.startswith("External benchmark ") or value.startswith("User-authorized replacement ")
        ):
            return "Use the declared public interface and hardware contract."
        if path[-2:] == ("verification_scope", "reason"):
            value = re.sub(r"\bbenchmark\b", "scope", value, flags=re.IGNORECASE)
            value = value.replace("qualification", "verification")
        if path[-2:] == ("compute", "organization"):
            value = value.replace("lifecycle benchmark configuration", "lifecycle configuration")
        value = value.replace("This benchmark uses", "This configuration uses")
        value = value.replace("bounded evaluation resource limit", "bounded simulation resource limit")
        value = value.replace(
            "Native public load/start/observation accounting, not an additional scored operation scenario.",
            "Native public load/start/observation accounting.",
        )
        value = value.replace(
            "Original full feature requirements remain mandatory; limited calibration controls cannot qualify them.",
            "All declared feature requirements remain mandatory.",
        )
        value = value.replace(
            "Use cold boot for numerical calibration.",
            "Run each independent job in a fresh simulator process.",
        )
        return value
    return deepcopy(value)


def frozen_contract_for_prompt(frozen: Mapping[str, Any]) -> dict[str, Any]:
    return _project(frozen)


def verification_context_for_prompt(context: Mapping[str, Any]) -> dict[str, Any]:
    """An explicit input boundary; adding bookkeeping never adds model context."""
    return _project({key: value for key, value in context.items() if key in _CONTEXT_FIELDS})


def worklist_for_prompt(rendered: str) -> str:
    """Keep references and exact API bindings while hiding controller field names."""
    try:
        parsed = yaml.safe_load(rendered)
    except yaml.YAMLError:
        return rendered
    if not isinstance(parsed, list):
        return rendered
    projected = _project(parsed)
    shared = {}
    import hashlib
    import json
    def references(value):
        if isinstance(value, dict):
            for key, item in list(value.items()):
                if key in {'retrieved_analogues', 'related_component_references'} and isinstance(item, list):
                    refs = []
                    for record in item:
                        local_keys = {'runtime_bindings', 'similarity_score', 'match_reasons',
                            'covered_capabilities', 'uncovered_capabilities', 'compatibility',
                            'reasons', 'reference_relevance_terms'}
                        local = {name: data for name, data in record.items() if name in local_keys}
                        body = {name: data for name, data in record.items() if name not in local_keys}
                        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
                        shared.setdefault(digest, body)
                        refs.append({'material_ref': digest, **local})
                    value[key] = refs
                else:
                    references(item)
        elif isinstance(value, list):
            for item in value: references(item)
    references(projected)
    # Preserve the historical list shape when no advisory retrieval is present.
    result = {'work_items': projected, 'shared_references': shared} if shared else projected
    return yaml.safe_dump(result, sort_keys=False, default_flow_style=False).rstrip()
