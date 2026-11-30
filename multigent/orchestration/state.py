"""Typed state shared by LangGraph hardware-design nodes.

The state is intentionally workload-agnostic. Large artifacts remain in files or
structured handoff objects; nodes return partial updates and LangGraph owns routing.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict


class HardwareDesignState(TypedDict, total=False):
    """Shared state for the Architect/RTL/verification/repair/synthesis workflow."""

    run_id: str
    user_request: str

    architecture_dir: str
    architecture_version: int
    architecture_status: str
    architecture_artifacts: dict[str, Any]
    architecture_conflict: dict[str, Any] | None
    architecture_revision: int
    architecture_revision_patch: dict[str, Any] | None
    max_architecture_revisions: int

    rtl_context: dict[str, Any]
    rtl_task_type: str
    rtl_feedback: dict[str, Any] | None
    rtl_status: str
    rtl_result: dict[str, Any]
    rtl_files: list[str]
    rtl_contract_version: int

    verification_context: dict[str, Any]
    verifier_status: str
    verifier_result: dict[str, Any]
    verifier_draft: dict[str, Any]
    verifier_domain_checkpoint: dict[str, Any] | None
    verifier_generation_trace: dict[str, Any]
    verifier_addressed_findings: list[int]
    verifier_review_status: str
    verifier_review_result: dict[str, Any] | None
    verifier_review_hashes: dict[str, Any]
    verification_plan: dict[str, Any]
    verification_status: str
    verification_evidence: dict[str, Any] | None
    verification_only: bool
    simulation_feedback_mode: Literal["debugger", "verifier"]
    stimulus_closure: dict[str, Any]
    max_stimulus_repair_iterations: int

    debugger_status: str
    debugger_verifier_findings: list[dict[str, Any]]
    diagnosis: dict[str, Any] | None
    repair_plan: dict[str, Any] | None

    synthesis_result: dict[str, Any] | None
    optimization_plan: dict[str, Any] | None

    repair_iteration: int
    max_repair_iterations: int
    ppa_iteration: int
    max_ppa_iterations: int
    needs_regression: bool

    failure_class: str | None
    status: str
    history: Annotated[list[dict[str, Any]], operator.add]
    errors: Annotated[list[str], operator.add]

    vivado_config: dict[str, Any]
    vivado_executable: str
    vivado_timeout: int
    ppa_objective: str
    ppa_status: str
    best_candidate: dict[str, Any] | None
    verifier_revision: int
    max_verifier_revisions: int
    frozen_hashes: dict[str, Any]
    verified_hashes: dict[str, Any]
    orchestration_error: str | None
    final_report: str
    external_vivado_bundle: str
    diagnostic_iteration: int
    max_diagnostic_iterations: int
    workspace_root: str
