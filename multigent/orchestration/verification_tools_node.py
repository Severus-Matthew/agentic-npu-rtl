"""Deterministic LangGraph node for RTL compile and cocotb regression."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from multigent.verifier_tool import (
    HISTORY_FILE,
    build_extension_coverage_plan,
    build_feature_extension_manifest,
    build_interface_coverage_plan,
    merge_coverage_plans,
    operation_plan_for_tests,
    rebuild_stimulus_history,
)
from multigent.agents.base import AgentRuntimeError
from multigent.intake.request_builder import WORKSPACE_ROOT
from dataclasses import dataclass
from multigent.tools.cocotb_runner import run_cocotb_regression, run_cold_cocotb_regression
from multigent.tools.verilator import run_verilator_lint

from .state import HardwareDesignState


@dataclass(frozen=True)
class PinnedRTLInputs:
    """Explicit local build inputs for a pre-existing RTL checkpoint."""

    root: Path
    top: str
    sources: tuple[Path, ...]
    include_dirs: tuple[Path, ...] = ()
    language: str = "1800-2017"
    timescale_override: str | None = None
    cold_process_per_module: bool = False
    simulation_seed: int | None = None


def verification_tools_node(state: HardwareDesignState, *,
                            rtl_inputs: PinnedRTLInputs | None = None) -> dict[str, Any]:
    """Run deterministic lint/elaboration first, then full cocotb regression."""

    if state.get("verifier_status") != "VERIFICATION_READY":
        raise AgentRuntimeError(
            "Deterministic verification requires verifier_status=VERIFICATION_READY"
        )
    plan = state.get("verification_plan")
    if not isinstance(plan, dict):
        raise AgentRuntimeError("verification_plan missing from graph state")

    architecture_version = int(state.get("architecture_version", 0))
    repair_iteration = int(state.get("repair_iteration", 0))
    tag = f"av{architecture_version}-r{repair_iteration}-p{state.get('ppa_iteration', 0)}-v{state.get('verifier_revision', 0)}"

    rtl_dir = WORKSPACE_ROOT / "rtl"
    verification_dir = WORKSPACE_ROOT / "verification"
    reference_dir = WORKSPACE_ROOT / "reference"
    tests_dir = WORKSPACE_ROOT / "tests"
    verification_dir.mkdir(parents=True, exist_ok=True)

    top_module = str(plan["top_module"])
    lint_inputs = {}
    sim_inputs = {}
    run_regression = run_cocotb_regression
    if rtl_inputs is not None:
        if top_module != rtl_inputs.top:
            raise AgentRuntimeError("Verification plan top does not match the pinned RTL top")
        rtl_dir = rtl_inputs.root
        lint_inputs = dict(source_files=rtl_inputs.sources, include_dirs=rtl_inputs.include_dirs,
                           hdl_language=rtl_inputs.language)
        sim_inputs = {**lint_inputs, "timescale_override": rtl_inputs.timescale_override}
        if rtl_inputs.cold_process_per_module:
            run_regression = run_cold_cocotb_regression
    lint = run_verilator_lint(
        rtl_dir=rtl_dir,
        top_module=top_module,
        report_path=verification_dir / f"verilator-lint-{tag}.json",
        **lint_inputs,
    )

    aggregate: dict[str, Any] = {
        "architecture_version": architecture_version,
        "repair_iteration": repair_iteration,
        "top_module": top_module,
        "regression_scope": "FULL",
        "verilator": lint,
        "cocotb": None,
    }

    if lint["status"] == "TOOL_UNAVAILABLE":
        aggregate["status"] = "TOOL_UNAVAILABLE"
        aggregate["failure_class"] = None
        _write_aggregate(verification_dir, tag, aggregate)
        return _state_update(
            verification_status="TOOL_UNAVAILABLE",
            evidence=aggregate,
            failure_class=None,
            status="VERIFICATION_TOOL_UNAVAILABLE",
        )

    if lint["status"] == "TIMEOUT":
        aggregate["status"] = "COMPILE_FAILURE"
        aggregate["failure_class"] = lint["failure_class"]
        _write_aggregate(verification_dir, tag, aggregate)
        return _state_update(
            verification_status="COMPILE_FAILURE",
            evidence=aggregate,
            failure_class=str(lint["failure_class"] or "UNKNOWN"),
            status="REPAIR_REQUIRED",
        )

    if lint["status"] != "PASS":
        aggregate["status"] = "COMPILE_FAILURE"
        aggregate["failure_class"] = lint["failure_class"]
        _write_aggregate(verification_dir, tag, aggregate)
        return _state_update(
            verification_status="COMPILE_FAILURE",
            evidence=aggregate,
            failure_class=str(lint["failure_class"] or "UNKNOWN"),
            status="REPAIR_REQUIRED",
        )

    test_modules = [str(item) for item in plan["regression_groups"]["full"]]
    frozen = state["verification_context"]["frozen_architecture"]
    verifier_result = state.get("verifier_result") or {}
    # Rebuild from the reviewed candidate, using the same extension compiler as
    # Verifier persistence. Omitting this branch drops required runtime bins.
    extension_manifest = build_feature_extension_manifest(
        frozen["architecture_contract"],
        verifier_result.get("feature_extensions", []),
        source_files=[*verifier_result.get("reference_files", []),
                      *verifier_result.get("test_files", [])],
        interface=frozen["interface_contract"],
    )
    coverage_plan = merge_coverage_plans(
        build_interface_coverage_plan(
            frozen["interface_contract"]
        ),
        operation_plan_for_tests(
            list(verifier_result.get("operation_coverage", [])),
            [item["content"] for item in verifier_result.get("test_files", [])],
            frozen["architecture_contract"], frozen["interface_contract"],
        ),
        build_extension_coverage_plan(extension_manifest),
    )
    coverage_plan["requirements"] = {
        "randomized_stimulus_enabled": state["verification_context"]["verification_policy"].get(
            "randomized_stimulus_enabled", True),
        "randomized_transactions_minimum": int(
            state["verification_context"]["verification_policy"].get(
                "randomized_transactions_minimum", 0
            )
        )
    }
    simulation = run_regression(
        rtl_dir=rtl_dir,
        top_module=top_module,
        tests_dir=tests_dir,
        reference_dir=reference_dir,
        test_modules=test_modules,
        seed=(rtl_inputs.simulation_seed if rtl_inputs is not None and rtl_inputs.simulation_seed is not None
              else int(plan["seed"])),
        build_dir=verification_dir / "build" / tag,
        report_path=verification_dir / f"cocotb-{tag}.json",
        timeout_seconds=int(plan["timeout_seconds"]),
        coverage_plan=coverage_plan,
        coverage_report_path=verification_dir / f"functional-coverage-{tag}.json",
        stimulus_ledger_report_path=verification_dir
        / f"stimulus-ledger-{tag}.json",
        **sim_inputs,
    )
    stimulus_history = rebuild_stimulus_history(verification_dir)
    history_summary = {
        "path": str(verification_dir / HISTORY_FILE),
        "run_count": stimulus_history["run_count"],
        "stimulus_count": stimulus_history["stimulus_count"],
        "unique_stimulus_count": stimulus_history["unique_stimulus_count"],
        "duplicate_execution_count": stimulus_history[
            "duplicate_execution_count"
        ],
    }
    simulation["stimulus_history"] = history_summary
    # run_cocotb_regression wrote its report before the cumulative history existed;
    # rewrite the versioned result so standalone readers see the same evidence.
    (verification_dir / f"cocotb-{tag}.json").write_text(
        json.dumps(simulation, indent=2) + "\n", encoding="utf-8"
    )
    aggregate["cocotb"] = simulation
    aggregate["stimulus_history"] = history_summary

    if simulation["status"] == "TOOL_UNAVAILABLE":
        aggregate["status"] = "TOOL_UNAVAILABLE"
        aggregate["failure_class"] = None
        _write_aggregate(verification_dir, tag, aggregate)
        return _state_update(
            verification_status="TOOL_UNAVAILABLE",
            evidence=aggregate,
            failure_class=None,
            status="VERIFICATION_TOOL_UNAVAILABLE",
        )

    if simulation["status"] == "PASS":
        aggregate["status"] = "PASS"
        aggregate["failure_class"] = None
        _write_aggregate(verification_dir, tag, aggregate)
        return _state_update(
            verification_status="PASS",
            evidence=aggregate,
            failure_class=None,
            status="VERIFIED_RTL",
        )

    failure_class = str(simulation.get("failure_class") or "UNKNOWN")
    coverage_failure = simulation["status"] == "COVERAGE_FAILURE"
    aggregate["status"] = "COVERAGE_FAILURE" if coverage_failure else "SIMULATION_FAILURE"
    aggregate["failure_class"] = failure_class
    _write_aggregate(verification_dir, tag, aggregate)
    return _state_update(
        verification_status=(
            "COVERAGE_FAILURE"
            if coverage_failure
            else "SIMULATION_TIMEOUT"
            if simulation["status"] == "TIMEOUT"
            else "SIMULATION_FAILURE"
        ),
        evidence=aggregate,
        failure_class=failure_class,
        status="REPAIR_REQUIRED",
    )


def _state_update(
    *,
    verification_status: str,
    evidence: dict[str, Any],
    failure_class: str | None,
    status: str,
) -> dict[str, Any]:
    return {
        "verification_status": verification_status,
        "verification_evidence": evidence,
        "debugger_verifier_findings": [],
        "failure_class": failure_class,
        "status": status,
        "needs_regression": verification_status != "PASS",
        "history": [
            {
                "stage": "deterministic_verification",
                "status": verification_status,
                "failure_class": failure_class,
            }
        ],
    }


def _write_aggregate(
    verification_dir: Path,
    tag: str,
    result: dict[str, Any],
) -> None:
    path = verification_dir / f"verification-result-{tag}.json"
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
