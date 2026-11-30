"""Deterministic routing functions for LangGraph workflow edges."""

from __future__ import annotations

from typing import Literal

from .state import HardwareDesignState
from .stimulus_closure import closure_retry_route, closure_route, has_measured_coverage_gap


StartRoute = Literal["architect", "rtl_generator", "verifier", "verifier_review", "verification_tools", "verification_repair", "stimulus_repair", "stimulus_closure_handoff", "diagnostic_probe", "debugger", "failed"]
ArchitectRoute = Literal["architect", "verifier", "failed"]
RTLRoute = Literal["architect", "verifier", "verification_tools", "failed"]
VerifierRoute = Literal["architect", "verifier_review", "verification_repair", "stimulus_repair", "stimulus_closure_handoff", "failed"]
VerifierReviewRoute = Literal["rtl_generator", "verification_tools", "verification_repair", "stimulus_repair", "stimulus_closure_handoff", "failed"]
VerificationRoute = Literal[
    "synthesis", "final_report", "debugger", "verification_repair", "stimulus_repair", "stimulus_closure_handoff", "repair_exhausted", "tool_unavailable", "failed"
]
DebuggerRoute = Literal["rtl_generator", "verification_repair", "diagnostic_probe", "synthesis", "final_report", "failed"]


def route_start(state: HardwareDesignState) -> StartRoute:
    """Resume from the most advanced explicitly supplied validated checkpoint."""

    history = state.get("history", [])
    local_feedback = state.get("simulation_feedback_mode") == "verifier"
    latest = history[-1] if history else {}
    stage = latest.get("stage")
    if latest.get("status") == "ERROR":
        if stage in {"architect", "rtl_generator", "verifier", "verifier_review", "verification_tools"}:
            return stage
        if local_feedback and stage in {"stimulus_repair", "stimulus_closure_handoff"}:
            return stage
        if not local_feedback and stage == "debugger":
            return "debugger"
    if state.get("architecture_conflict") and (
        state.get("rtl_status") == "ARCHITECTURE_CONFLICT"
        or state.get("verifier_status") == "ARCHITECTURE_CONFLICT"
        or state.get("architecture_status") in {"SEMANTIC_VALIDATION_FAILED", "SPEC_CONFLICT"}
    ):
        return "architect" if _architecture_revision_available(state) else "failed"
    if not local_feedback and stage == 'stimulus_closure' and (state.get('stimulus_closure') or {}).get('handed_off'):
        return 'debugger'
    if (not local_feedback and stage == "debugger" and latest.get("status") == "VERIFICATION_REPAIR_REQUIRED"
            and state.get("debugger_status") == "VERIFICATION_REPAIR_REQUIRED"):
        return "verification_repair" if _verifier_repair_available(state) else "failed"
    if not local_feedback and state.get("debugger_status") == "EVIDENCE_INSUFFICIENT" and state.get("max_diagnostic_iterations",0)>state.get("diagnostic_iteration",0):
        return "diagnostic_probe"
    if state.get("architecture_status") == "READY":
        if state.get("verifier_status") == "VERIFICATION_READY" and state.get("verification_plan"):
            if state.get("verifier_review_status") in {"APPROVED", "VERIFIER_REPAIR_REQUIRED"}:
                return route_after_verifier_review(state)
            return "verifier_review"
        return "verifier"
    return "architect"


def route_after_architect(state: HardwareDesignState) -> ArchitectRoute:
    status = state.get("architecture_status")
    if status == "READY":
        return "verifier"
    if status == "SPEC_CONFLICT":
        return "failed"
    if status == "SEMANTIC_VALIDATION_FAILED":
        return "architect" if _architecture_revision_available(state) else "failed"
    raise ValueError(f"Cannot route unknown architecture_status={status!r}")


def route_after_rtl(state: HardwareDesignState) -> RTLRoute:
    """Keep the verifier frozen across RTL-only repair iterations."""

    status = state.get("rtl_status")
    if status == "RTL_GENERATED":
        verifier_frozen = (
            state.get("verifier_status") == "VERIFICATION_READY"
            and bool(state.get("verification_plan"))
            and state.get("verifier_review_status") == "APPROVED"
        )
        if verifier_frozen:
            return "verification_tools"
        return "verifier"
    if status == "ARCHITECTURE_CONFLICT":
        return "architect" if _architecture_revision_available(state) else "failed"
    if status == "REPAIR_BLOCKED":
        return "failed"
    raise ValueError(f"Cannot route unknown rtl_status={status!r}")


def route_after_verifier(state: HardwareDesignState) -> VerifierRoute:
    status = state.get("verifier_status")
    if status == "VERIFICATION_READY":
        return "verifier_review"
    if status == "ARCHITECTURE_CONFLICT":
        return "architect" if _architecture_revision_available(state) else "failed"
    if status == "SEMANTIC_VALIDATION_FAILED":
        closure = closure_retry_route(state)
        if closure:
            return closure
        return "verification_repair" if _verifier_repair_available(state) else "failed"
    raise ValueError(f"Cannot route unknown verifier_status={status!r}")


def route_after_verifier_review(state: HardwareDesignState) -> VerifierReviewRoute:
    status = state.get("verifier_review_status")
    if status == "APPROVED":
        if state.get("rtl_task_type") == "CONTRACT_FIXED":
            return "rtl_generator"
        return "verification_tools" if state.get("rtl_status") == "RTL_GENERATED" else "rtl_generator"
    if status == "VERIFIER_REPAIR_REQUIRED":
        closure = closure_retry_route(state)
        if closure:
            return closure
        return "verification_repair" if _verifier_repair_available(state) else "failed"
    raise ValueError(f"Cannot route unknown verifier_review_status={status!r}")


def route_after_verification(state: HardwareDesignState) -> VerificationRoute:
    """Only deterministic tool status determines functional pass/fail routing."""

    status = state.get("verification_status")
    local_feedback = state.get("simulation_feedback_mode") == "verifier"
    closure = closure_route(state)
    if closure:
        return closure
    if status == "PASS":
        if not local_feedback and has_measured_coverage_gap(state):
            return "debugger"
        return "final_report" if state.get("verification_only") else "synthesis"
    if status == "TOOL_UNAVAILABLE":
        return "tool_unavailable"
    if status == "COVERAGE_FAILURE":
        if not local_feedback:
            return "debugger"
        return "verification_repair" if _verifier_repair_available(state) else "failed"
    if status in {
        "COMPILE_FAILURE",
        "SIMULATION_FAILURE",
        "SIMULATION_TIMEOUT",
    }:
        return "debugger" if not local_feedback and _repair_available(state) else "repair_exhausted"
    raise ValueError(f"Cannot route unknown verification_status={status!r}")


def route_after_debugger(state: HardwareDesignState) -> DebuggerRoute:
    status = state.get("debugger_status")
    if status == "VERIFICATION_REPAIR_REQUIRED":
        return "verification_repair" if _verifier_repair_available(state) else "failed"
    if status == "REPAIR_PLAN_READY":
        return "rtl_generator"
    if status == "COVERAGE_REVIEW_COMPLETE":
        if state.get("verification_status") != "PASS" or not has_measured_coverage_gap(state):
            return "failed"
        return "final_report" if state.get("verification_only") else "synthesis"
    if status == "EVIDENCE_INSUFFICIENT":
        if state.get("max_diagnostic_iterations", 0) > state.get("diagnostic_iteration", 0):
            return "diagnostic_probe"
        if state.get("verification_status") == "PASS" and has_measured_coverage_gap(state):
            return "final_report" if state.get("verification_only") else "synthesis"
        return "failed"
    raise ValueError(f"Cannot route unknown debugger_status={status!r}")


def _architecture_revision_available(state: HardwareDesignState) -> bool:
    current = int(state.get("architecture_revision", 0))
    maximum = int(state.get("max_architecture_revisions", 2))
    return current < maximum


def _repair_available(state: HardwareDesignState) -> bool:
    current = int(state.get("repair_iteration", 0))
    maximum = int(state.get("max_repair_iterations", 5))
    return current < maximum


def _verifier_repair_available(state):
    # A new contract needs an independent verifier and its own bounded repair budget.
    # Keep the global revision ID monotonic for unique artifact names.
    history=state.get('history',[])
    architectures=[
        i for i,event in enumerate(history)
        if event.get('stage')=='architect'
        and event.get('status')=='READY'
        and event.get('architect_decision')!='CONTRACT_CONFIRMED'
    ]
    used=max(0, state.get('verifier_revision',0) - sum(
        event.get('stage') == 'stimulus_repair' for event in history))
    if architectures:
        used=sum(event.get('stage')=='verification_repair' for event in history[architectures[-1]+1:])
    return used < state.get('max_verifier_revisions',2)
