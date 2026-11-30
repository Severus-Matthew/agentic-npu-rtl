"""API-backed generic Debugger / repair-planning agent.

The Debugger consumes frozen contracts, current RTL, frozen verifier artifacts, and
authoritative deterministic failure evidence. It never edits RTL. Its structured
repair plan is routed by LangGraph to the existing RTL Generator in
``FUNCTIONAL_REPAIR`` mode.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Mapping

import yaml
from jsonschema import Draft202012Validator

from multigent.intake.request_builder import WORKSPACE_ROOT
from multigent.orchestration.stimulus_closure import has_measured_coverage_gap
from multigent.verifier_tool.tb_validation.debugger_feedback import (
    findings_from_debugger, verifier_repair_evidence,
)

from .base import APIAgent, AgentConfig, AgentRuntimeError, SCHEMA_ROOT


DEBUGGER_OUTPUT_SCHEMA = SCHEMA_ROOT / "debugger_output.schema.json"
DIAGNOSIS_SCHEMA = SCHEMA_ROOT / "diagnosis.schema.json"
REPAIR_PLAN_SCHEMA = SCHEMA_ROOT / "repair_plan.schema.json"

CAUSE_PRIORITY = (
    "RTL_DESIGN",
    "GOLDEN_MODEL",
    "LLM_OPERATION_ASSERTION",
    "TESTBENCH_INFRASTRUCTURE",
    "CONTRACT_GENERATED_PROTOCOL_ASSERTION",
)


def bounded_evidence(value, limit=6000):
    """Keep prompts bounded while full deterministic evidence remains on disk."""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit//3] + "\n[TRUNCATED: full evidence retained in run artifacts]\n" + value[-2*limit//3:]
    if isinstance(value, dict):
        return {key:bounded_evidence(item,limit) for key,item in value.items()}
    if isinstance(value, list):
        return [bounded_evidence(item,limit) for item in value[-128:]]
    return value


class DebuggerAgent(APIAgent):
    """Diagnose deterministic RTL failures and emit constrained repair plans."""

    def __init__(self, *, model: str | None = None, api_mode: str | None = None) -> None:
        super().__init__(
            AgentConfig(
                name="debugger",
                role_skill="debugger",
                model=model or os.getenv("NPU_AGENT_MODEL", "gpt-5.3-codex"),
                api_mode=api_mode or os.getenv("NPU_AGENT_API_MODE", "responses"),
            )
        )

    def load_instructions(self) -> str:
        if not self.role_skill_path.is_file():
            raise FileNotFoundError(self.role_skill_path)
        return (
            "# DEBUGGER TECHNICAL SKILL\n\n"
            + self.role_skill_path.read_text(encoding="utf-8")
            + "\n"
        )

    def run(
        self,
        context: Mapping[str, Any],
        *,
        workspace_dir: Path | None = None,
        run_id: str = "manual",
    ) -> dict[str, Any]:
        self._validate_context(context)
        root = workspace_dir or WORKSPACE_ROOT
        diagnostics_dir = root / "diagnostics"
        diagnostics_dir.mkdir(parents=True, exist_ok=True)

        result = self.run_structured(
            task=self._build_task(context),
            schema_path=DEBUGGER_OUTPUT_SCHEMA,
            log_name=f"debugger-{run_id}.json",
        )
        self._validate_result(result=result, context=context)

        diagnosis = dict(result["diagnosis"])
        (diagnostics_dir / "diagnosis.json").write_text(
            json.dumps(diagnosis, indent=2) + "\n", encoding="utf-8"
        )
        if result["repair_plan"] is not None:
            repair_plan = dict(result["repair_plan"])
            (diagnostics_dir / "repair_plan.json").write_text(
                json.dumps(repair_plan, indent=2) + "\n", encoding="utf-8"
            )
        return result

    def run_from_state(self, state: Mapping[str, Any]) -> dict[str, Any]:
        context = self.build_context_from_state(state)
        run_id = str(state.get("run_id", "langgraph"))
        architecture_version = int(state.get("architecture_version", 0))
        current_repair = int(state.get("repair_iteration", 0))
        node_run_id = f"{run_id}-debug-av{architecture_version}-r{current_repair}"
        result = self.run(context, run_id=node_run_id)

        update: dict[str, Any] = {
            "debugger_status": result["status"],
            "diagnosis": result["diagnosis"],
            "repair_plan": result["repair_plan"],
            "debugger_verifier_findings": result.get("verifier_findings", []),
        }

        if result["status"] == "REPAIR_PLAN_READY":
            next_repair = current_repair + 1
            update.update(
                {
                    "repair_iteration": next_repair,
                    "rtl_task_type": "FUNCTIONAL_REPAIR",
                    "rtl_feedback": {
                        "source": "debugger",
                        "repair_iteration": next_repair,
                        "diagnosis": result["diagnosis"],
                        "repair_plan": result["repair_plan"],
                        "verification_evidence": context["verification_evidence"],
                        "frozen_verifier": True,
                    },
                    "needs_regression": True,
                }
            )
        return update

    @staticmethod
    def _load_mapping(path: Path) -> dict[str, Any]:
        raw = path.read_text(encoding="utf-8")
        value = json.loads(raw) if path.suffix.lower() == ".json" else yaml.safe_load(raw)
        if not isinstance(value, dict):
            raise AgentRuntimeError(f"Expected mapping artifact at {path}")
        return value

    @classmethod
    def _load_verification_artifact(
        cls, path_value: object, *, verification_dir: Path
    ) -> dict[str, Any] | None:
        if not isinstance(path_value, str) or not path_value.strip():
            return None
        path = Path(path_value).resolve()
        try:
            path.relative_to(verification_dir.resolve())
        except ValueError:
            return None
        if not path.is_file() or path.suffix.lower() not in {".json", ".yaml", ".yml"}:
            return None
        return cls._load_mapping(path)

    @classmethod
    def _verification_artifact_evidence(
        cls, evidence: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Load only artifacts from the failed run that aid root-cause ranking."""

        verification_dir = WORKSPACE_ROOT / "verification"
        cocotb = evidence.get("cocotb")
        cocotb = cocotb if isinstance(cocotb, Mapping) else {}
        functional = cocotb.get("functional_coverage")
        functional = functional if isinstance(functional, Mapping) else {}
        ledger_summary = cocotb.get("stimulus_ledger")
        ledger_summary = ledger_summary if isinstance(ledger_summary, Mapping) else {}
        coverage = cls._load_verification_artifact(
            functional.get("report_path"), verification_dir=verification_dir
        )
        if coverage is None and functional:
            coverage = functional
        ledger = cls._load_verification_artifact(
            ledger_summary.get("path"), verification_dir=verification_dir
        )
        plan_path = verification_dir / "combined_coverage_plan.yaml"
        plan = cls._load_mapping(plan_path) if plan_path.is_file() else None
        return {
            "coverage_plan": plan,
            "coverage_report": (
                {
                    "path": functional.get("report_path"),
                    "status": coverage.get("status"),
                    "assertion_failures": coverage.get("assertion_failures", []),
                    "failure_records": coverage.get("failure_records", []),
                    "last_observed_snapshot": coverage.get("last_observed_snapshot", {}),
                    "operation_sampling": coverage.get("operation_sampling", []),
                    "coverage_percent": coverage.get("coverage_percent"),
                    "hit_bins": coverage.get("hit_bins"),
                    "required_bins": coverage.get("required_bins"),
                    "missing_bins": coverage.get("missing_bins", []),
                    "covered_bins": coverage.get("covered_bins", []),
                    "bin_hits": coverage.get("bin_hits", {}),
                    "solver_reachability": coverage.get("solver_reachability", []),
                }
                if coverage is not None
                else None
            ),
            "stimulus_ledger": (
                {
                    "path": ledger_summary.get("path"),
                    "status": ledger.get("status"),
                    "most_recent_checked_stimuli": list(ledger.get("records", []))[-8:],
                }
                if ledger is not None
                else None
            ),
        }

    @classmethod
    def build_context_from_state(cls, state: Mapping[str, Any]) -> dict[str, Any]:
        evidence = state.get("verification_evidence")
        if not isinstance(evidence, Mapping):
            raise AgentRuntimeError(
                "Debugger requires authoritative state['verification_evidence']"
            )
        failure_class = state.get("failure_class")
        if state.get("verification_status") == "PASS" and has_measured_coverage_gap(state):
            failure_class = failure_class or "UNKNOWN"
        if not isinstance(failure_class, str) or not failure_class.strip():
            raise AgentRuntimeError("Debugger requires state['failure_class']")

        architecture_dir = Path(
            state.get("architecture_dir", WORKSPACE_ROOT / "architecture")
        )
        frozen = {
            "architecture_contract": cls._load_mapping(
                architecture_dir / "architecture_contract.yaml"
            ),
            "interface_contract": cls._load_mapping(
                architecture_dir / "interface_contract.yaml"
            ),
            "module_manifest": cls._load_mapping(
                architecture_dir / "module_manifest.json"
            ),
            "acceptance_criteria": cls._load_mapping(
                architecture_dir / "acceptance_criteria.yaml"
            ),
        }

        rtl_dir = WORKSPACE_ROOT / "rtl"
        rtl = {
            path.relative_to(rtl_dir).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(rtl_dir.rglob("*"))
            if path.is_file() and path.suffix in {".v", ".sv"}
        }
        if not rtl:
            raise AgentRuntimeError("Debugger requires existing RTL source")

        reference_dir = WORKSPACE_ROOT / "reference"
        tests_dir = WORKSPACE_ROOT / "tests"
        reference = {
            path.name: path.read_text(encoding="utf-8")
            for path in sorted(reference_dir.glob("*.py"))
        }
        tests = {
            path.name: path.read_text(encoding="utf-8")
            for path in sorted(tests_dir.glob("*.py"))
        }

        repair_refs = verifier_repair_evidence(evidence.get("cocotb") or {})
        return {
            "user_request": str(state.get("user_request", "")),
            "architecture_version": int(state.get("architecture_version", 0)),
            "repair_iteration": int(state.get("repair_iteration", 0)),
            "failure_class": failure_class,
            "verification_status": str(state.get("verification_status", "")),
            "stimulus_closure": bounded_evidence(dict(state.get("stimulus_closure") or {})),
            "verification_evidence": bounded_evidence(dict(evidence)),
            "failed_run_artifacts": bounded_evidence(
                cls._verification_artifact_evidence(evidence)
            ),
            "frozen_architecture": frozen,
            "current_rtl": rtl,
            "frozen_reference": reference,
            "frozen_tests": tests,
            "frozen_operation_coverage": (state.get("verifier_result") or {}).get("operation_coverage", []),
            "verifier_repair_evidence_refs": [ref for ref in repair_refs if not ref.startswith("bin:")],
            "prior_diagnosis": state.get("diagnosis"),
            "prior_repair_plan": state.get("repair_plan"),
            "history": list(state.get("history", []))[-12:],
            "provenance": {
                "deterministic_evidence_authoritative": True,
                "tests_frozen_during_functional_repair": True,
                "debugger_may_edit_rtl": False,
            },
            "root_cause_policy": {
                "priority_order": list(CAUSE_PRIORITY),
                "lower_priority_requires_eliminating_every_higher_priority": True,
                "contract_generated_protocol_assertions_are_code_owned": True,
            },
        }

    @staticmethod
    def _manifest_modules(context: Mapping[str, Any]) -> set[str]:
        manifest = context["frozen_architecture"]["module_manifest"]
        return {str(item["name"]) for item in manifest["modules"]}

    @staticmethod
    def _interface_signals(context: Mapping[str, Any]) -> set[str]:
        interface = context["frozen_architecture"]["interface_contract"]
        return {str(item["name"]) for item in interface.get("signals", [])}

    @classmethod
    def _validate_context(cls, context: Mapping[str, Any]) -> None:
        required = {
            "failure_class",
            "verification_status",
            "verification_evidence",
            "failed_run_artifacts",
            "frozen_architecture",
            "current_rtl",
            "frozen_reference",
            "frozen_tests",
            "provenance",
            "root_cause_policy",
        }
        missing = sorted(required - set(context))
        if missing:
            raise AgentRuntimeError(f"Debugger context missing fields: {missing}")
        closure_handoff = (context.get("stimulus_closure") or {}).get("handed_off") is True
        passing_gap = context["verification_status"] == "PASS" and has_measured_coverage_gap(context)
        if context["verification_status"] not in {
            "COMPILE_FAILURE",
            "SIMULATION_FAILURE",
            "SIMULATION_TIMEOUT",
            "COVERAGE_FAILURE",
        } and not passing_gap and not (closure_handoff and context["verification_status"] in {'PASS', 'PENDING'}):
            raise AgentRuntimeError(
                "Debugger requires a deterministic verification failure or a measured coverage gap"
            )
        provenance = context["provenance"]
        if not isinstance(provenance, Mapping):
            raise AgentRuntimeError("Debugger provenance must be a mapping")
        if provenance.get("deterministic_evidence_authoritative") is not True:
            raise AgentRuntimeError("Debugger context must mark tool evidence authoritative")
        if provenance.get("tests_frozen_during_functional_repair") is not True:
            raise AgentRuntimeError("Functional repair must preserve frozen verifier artifacts")

    @classmethod
    def _validate_result(
        cls, *, result: Mapping[str, Any], context: Mapping[str, Any]
    ) -> None:
        diagnosis = result["diagnosis"]
        repair_plan = result["repair_plan"]
        status = result["status"]
        verifier_findings = result.get("verifier_findings", [])
        if status != "VERIFICATION_REPAIR_REQUIRED" and verifier_findings:
            raise AgentRuntimeError("Only a Verifier repair may carry verifier_findings")

        Draft202012Validator(
            json.loads(DIAGNOSIS_SCHEMA.read_text(encoding="utf-8"))
        ).validate(diagnosis)
        if repair_plan is not None:
            Draft202012Validator(
                json.loads(REPAIR_PLAN_SCHEMA.read_text(encoding="utf-8"))
            ).validate(repair_plan)

        manifest_modules = cls._manifest_modules(context)
        diagnosed_modules = set(map(str, diagnosis["affected_modules"]))
        unknown = sorted(diagnosed_modules - manifest_modules)
        if unknown:
            raise AgentRuntimeError(f"Debugger diagnosed undeclared modules: {unknown}")
        if context["failure_class"] not in {"UNKNOWN", "SIMULATION_TIMEOUT", "COVERAGE_MISS"} and str(diagnosis["failure_class"]) != str(context["failure_class"]):
            raise AgentRuntimeError(
                "Debugger failure_class must preserve deterministic tool classification"
            )
        if not diagnosis["evidence"]:
            raise AgentRuntimeError("Debugger diagnosis requires concrete evidence")

        ranking = list(diagnosis["cause_ranking"])
        by_domain = {str(item["domain"]): item for item in ranking}
        if set(by_domain) != set(CAUSE_PRIORITY) or len(by_domain) != len(ranking):
            raise AgentRuntimeError(
                "Debugger cause_ranking must contain every root-cause domain exactly once"
            )
        for priority, domain in enumerate(CAUSE_PRIORITY, start=1):
            if int(by_domain[domain]["priority"]) != priority:
                raise AgentRuntimeError(
                    "Debugger cause_ranking does not preserve the required priority order"
                )
        root_domain = str(diagnosis["root_cause_domain"])
        root_priority = CAUSE_PRIORITY.index(root_domain) + 1
        if status not in {"EVIDENCE_INSUFFICIENT", "COVERAGE_REVIEW_COMPLETE"}:
            if by_domain[root_domain]["assessment"] != "SUPPORTED":
                raise AgentRuntimeError("Selected Debugger root cause must be SUPPORTED")
            unresolved_higher = [
                domain
                for domain in CAUSE_PRIORITY[: root_priority - 1]
                if by_domain[domain]["assessment"] != "ELIMINATED"
            ]
            if unresolved_higher:
                raise AgentRuntimeError(
                    "A lower-priority root cause requires concrete elimination of "
                    f"higher-priority domains: {unresolved_higher}"
                )

        if status == "REPAIR_PLAN_READY":
            closure = context.get("stimulus_closure") or {}
            if context["verification_status"] == "PASS" or (
                closure.get('handed_off') and not closure.get('has_functional_failure_evidence')
            ):
                raise AgentRuntimeError('Unhit coverage alone cannot authorize an RTL repair; diagnose stimulus, predicate or observation evidence')
            if root_domain != "RTL_DESIGN":
                raise AgentRuntimeError("RTL repair requires root_cause_domain=RTL_DESIGN")
            if not isinstance(repair_plan, Mapping):
                raise AgentRuntimeError("REPAIR_PLAN_READY requires repair_plan")
            affected = set(map(str, repair_plan["affected_modules"]))
            if not affected:
                raise AgentRuntimeError("Repair plan requires at least one affected module")
            if affected != diagnosed_modules:
                raise AgentRuntimeError(
                    "repair_plan.affected_modules must match diagnosed affected_modules"
                )
            expected_protected = manifest_modules - affected
            if set(map(str, repair_plan["protected_modules"])) != expected_protected:
                raise AgentRuntimeError(
                    "repair_plan must protect every unaffected manifest module"
                )
            if set(map(str, repair_plan["protected_interfaces"])) != cls._interface_signals(context):
                raise AgentRuntimeError(
                    "functional repair must protect every frozen top-level interface signal"
                )
            if float(diagnosis["confidence"]) < 0.60:
                raise AgentRuntimeError(
                    "Low-confidence diagnosis may not authorize an RTL repair"
                )
            if repair_plan["regression_required"] != "FULL":
                raise AgentRuntimeError("Functional RTL repair requires FULL regression")

        elif status == "VERIFICATION_REPAIR_REQUIRED":
            if repair_plan is not None or diagnosed_modules:
                raise AgentRuntimeError("Verification repair must not authorize RTL edits")
            if diagnosis["failure_class"] != "TESTBENCH_ERROR" or diagnosis["confidence"] < 0.8:
                raise AgentRuntimeError("Verification repair requires high-confidence TESTBENCH_ERROR evidence")
            if root_domain not in {
                "GOLDEN_MODEL",
                "LLM_OPERATION_ASSERTION",
                "TESTBENCH_INFRASTRUCTURE",
            }:
                raise AgentRuntimeError(
                    "Verification repair requires a verifier-owned root-cause domain"
                )
            sources = {f"{owner}/{name}": text for owner, files in (
                ("tests", context["frozen_tests"]), ("reference", context["frozen_reference"])
            ) for name, text in files.items()}
            try:
                findings = findings_from_debugger(
                    verifier_findings, sources=sources,
                    simulation=context["verification_evidence"].get("cocotb") or {},
                    operation_coverage=context.get("frozen_operation_coverage", []),
                )
            except ValueError as exc:
                raise AgentRuntimeError(str(exc)) from exc
            def supports_root(item):
                kind = item["target_kind"]
                if kind == "GOLDEN_MODEL":
                    return root_domain == "GOLDEN_MODEL"
                if kind == "CHECKER":
                    # Protocol/checking infrastructure and operation assertions
                    # share the CHECKER repair kind. Keep explicit operation IDs
                    # in the higher-priority assertion domain.
                    return root_domain == "LLM_OPERATION_ASSERTION" or (
                        root_domain == "TESTBENCH_INFRASTRUCTURE"
                        and not (item.get("check_id") or "").startswith("operation.")
                    )
                return root_domain == "TESTBENCH_INFRASTRUCTURE"

            if not any(supports_root(item) for item in findings):
                raise AgentRuntimeError("Verification repair requires a grounded finding for its selected root cause")

        elif status == "COVERAGE_REVIEW_COMPLETE":
            if context["verification_status"] != "PASS" or not has_measured_coverage_gap(context):
                raise AgentRuntimeError("Coverage review completion requires a passing run with a measured unhit bin")
            if repair_plan is not None or diagnosed_modules:
                raise AgentRuntimeError("Coverage review completion cannot authorize RTL edits")

        elif status == "EVIDENCE_INSUFFICIENT":
            if repair_plan is not None:
                raise AgentRuntimeError(
                    "EVIDENCE_INSUFFICIENT must not authorize a repair"
                )
            if not diagnosis["additional_evidence_requested"]:
                raise AgentRuntimeError(
                    "EVIDENCE_INSUFFICIENT must request specific deterministic evidence"
                )
        else:
            raise AgentRuntimeError(f"Unknown Debugger status: {status!r}")

    @staticmethod
    def _build_task(context: Mapping[str, Any]) -> str:
        serialized = yaml.safe_dump(dict(context), sort_keys=False, default_flow_style=False)
        return f"""Diagnose the deterministic verification result and produce a constrained decision.

RULES
-----
1. Treat deterministic verification evidence as authoritative. Establish any fatal
   failure before reading current RTL and separate fatal errors from warnings.
   A passing simulation can still have measured unhit bins.
   Use failed_run_artifacts for the actual assertion, recent all-interface snapshots,
   related signal names, and most recent oracle-checked stimuli. Full artifacts stay
   on disk; do not infer a missing value from a truncated log.
   When a failure record includes protocol_edge_evidence, use the independently
   observed public-port acceptances to verify what the authored checker counted.
   A zero authored count does not establish zero DUT transfers when that evidence
   records accepting edges. Check scope and reset epochs before comparing counts.
2. Expected behavior comes from the frozen architecture/interface and frozen
   independent verifier artifacts. Never weaken or edit tests/reference behavior.
   Assess root causes in this strict order: RTL_DESIGN, GOLDEN_MODEL,
   LLM_OPERATION_ASSERTION, TESTBENCH_INFRASTRUCTURE,
   CONTRACT_GENERATED_PROTOCOL_ASSERTION. Fill cause_ranking with all five domains.
   A lower-ranked cause is allowed only after each higher-ranked
   cause is ELIMINATED using concrete source/tool/snapshot evidence, not intuition.
   Code-owned protocol assertions are presumed correct because they were generated
   from the frozen taxonomy and their exact bound source is visible in frozen_tests.
   Question one only when its expression or binding concretely contradicts the frozen
   contract or independent signal evidence. Within verifier-owned TB logic, inspect
   LLM-generated operation assertions before generic driver/test infrastructure.
3. Return REPAIR_PLAN_READY only for a coherent RTL-only patch. The plan must name
   exactly the affected manifest modules, protect every other manifest module, list
   every frozen top-level interface signal in protected_interfaces, and require FULL
   regression.
4. The approved frozen TB is the executable answer sheet for this regression.
   Debugger has no Architect route and must never request a contract change. For a
   functional mismatch, produce an RTL repair when RTL_DESIGN is supported. Route
   back to Verifier only when concrete Python/oracle/checker evidence proves a
   high-confidence verifier-owned defect; do not reinterpret expected behavior.
5. Return EVIDENCE_INSUFFICIENT rather than proposing a broad speculative rewrite
   when the available deterministic evidence is inadequate.
6. Do not emit RTL code. Describe the conceptual repair precisely enough for the RTL
   Generator to implement while preserving all unaffected behavior.
7. Preserve any specific deterministic failure_class supplied in the context.
   Refine UNKNOWN, SIMULATION_TIMEOUT or COVERAGE_MISS when evidence supports it.
8. REPAIR_PLAN_READY means RTL_DESIGN is the supported root cause.
   VERIFICATION_REPAIR_REQUIRED is permitted only for a high-confidence
   GOLDEN_MODEL, LLM_OPERATION_ASSERTION, or TESTBENCH_INFRASTRUCTURE defect after
   RTL_DESIGN and every intervening higher-priority domain were concretely eliminated.
9. Review measured missing bins and any retained execution history. For a passing
   simulation with unhit bins, return COVERAGE_REVIEW_COMPLETE with no repair plan
   and no affected modules when no concrete verifier defect requires repair.
   Record the likely stimulus or sampling gap and any unresolved reachability.
   Return VERIFICATION_REPAIR_REQUIRED only with concrete evidence of a
   verifier-owned defect. Never authorize RTL changes from a passing coverage
   review. Preserve solver-confirmed legal witnesses as reachability
   evidence, not measured DUT coverage. Diagnose packing/traffic/sampling and
   predicate meaning separately. Missing evidence or an UNKNOWN/timeout solver
   result does not prove a bin impossible. Do not discard earlier assertion errors
   because a later stimulus run passed; request a specific replay when needed.
10. For VERIFICATION_REPAIR_REQUIRED, return one verifier_findings item per
    separately supported defect. Identify the kind, owned tests/ or reference/
    path, one-based line and exact source line. Include the exact assertion
    check_id or coverage bin_id where applicable. For an operation coverage
    predicate in frozen_operation_coverage, use bin_id and null source fields.
    Use the existing verifier_repair_evidence_refs or bin:<exact measured bin ID>.
    failure:N indexes the bounded cocotb failure records from 1. If citing a
    simulator log, quote its exact diagnostic text in log_excerpt. Use null for
    fields that do not apply. Describe the contract expectation, what the source
    or observation violates, and the smallest concrete correction at that target.
    A zero hit count alone does not justify any finding. For a STIMULUS finding,
    identify either an execution diagnostic for invalid sequencing or the
    reachable bin and missing traffic. For COVERAGE_PREDICATE
    identify which contract behavior the current predicate misclassifies. For
    COVERAGE_SAMPLING identify which observation or sampling event is wrong.
    Use separate CHECKER, GOLDEN_MODEL, and DRIVER findings where supported.
    Do not suggest RTL, contract, or code-owned monitor edits in these findings.
    Return an empty verifier_findings array for every other status.

DEBUGGER CONTEXT
----------------
{serialized}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Run generic RTL Debugger Agent")
    parser.add_argument("--context", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--model", default=None)
    parser.add_argument(
        "--api-mode", choices=["responses", "chat_completions"], default=None
    )
    args = parser.parse_args()
    context = DebuggerAgent._load_mapping(args.context)
    result = DebuggerAgent(model=args.model, api_mode=args.api_mode).run(
        context, run_id=args.run_id
    )
    print(
        json.dumps(
            {
                "status": result["status"],
                "failure_class": result["diagnosis"]["failure_class"],
                "affected_modules": result["diagnosis"]["affected_modules"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
