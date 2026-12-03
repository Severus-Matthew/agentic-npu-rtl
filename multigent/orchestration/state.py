"""Typed state shared by LangGraph hardware-design nodes.

The state is intentionally workload-agnostic. Large artifacts remain in files or
structured handoff objects; nodes return partial updates and LangGraph owns routing.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class HardwareDesignState(TypedDict, total=False):
    """Shared state for the Architect/RTL/verification/repair/synthesis workflow."""

    run_id: str
    model: str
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
    verifier_addressed_findings: list[int]
    verifier_review_status: str
    verifier_review_result: dict[str, Any] | None
    verifier_review_hashes: dict[str, Any]
    verification_plan: dict[str, Any]
    verification_status: str
    verification_evidence: dict[str, Any] | None
    verification_only: bool

    debugger_status: str
    diagnosis: dict[str, Any] | None
    repair_plan: dict[str, Any] | None

    synthesis_result: dict[str, Any] | None
    synthesis_failure: dict[str, Any] | None
    synthesis_repair_iteration: int
    max_synthesis_repair_iterations: int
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

    contract_review_status: str
    contract_review_result: dict[str, Any]
    contract_review_hashes: dict[str, str]
    contract_review_revision: int
    max_contract_review_revisions: int
    architecture_escalation: int
    max_architecture_escalations: int
    repair_cycle_iteration: int
    rtl_branch_update: dict[str, Any]
    tb_branch_update: dict[str, Any]
    rtl_contract_critique: dict[str, Any]
    tb_contract_critique: dict[str, Any]
    escalation_result: dict[str, Any]
