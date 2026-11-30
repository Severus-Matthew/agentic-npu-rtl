"""Build machine-owned context around a minimal hardware-accelerator request.

The user supplies computational/behavioral intent only. This module does not
invent architecture. It adds fixed technical project constraints and records
which unspecified choices belong to the Architect. Downstream context is
assembled deterministically from the original request, those fixed constraints,
and the frozen Architect artifacts.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
MULTIGENT_ROOT = REPO_ROOT / "multigent"
PROJECT_CONSTRAINTS_PATH = MULTIGENT_ROOT / "config" / "project_constraints.yaml"
WORKSPACE_ROOT = Path(os.environ.get("NPU_WORKSPACE_ROOT", str(MULTIGENT_ROOT / "workspace"))).resolve()


def load_project_constraints(path: Path = PROJECT_CONSTRAINTS_PATH) -> dict[str, Any]:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise TypeError("Project constraints must decode to a mapping/object.")
    return value


def build_architect_intake(user_request: str) -> dict[str, Any]:
    """Combine raw user intent with fixed technical policy for the Architect.

    No microarchitecture defaults are injected here. Anything under
    ``architect_must_decide_when_unspecified`` is explicitly delegated to the
    Architect unless the user already specified it in natural language.
    """

    request = user_request.strip()
    if not request:
        raise ValueError("User request must not be empty.")

    project = load_project_constraints()
    return {
        "user_request": request,
        "project_constraints": {
            "rtl_constraints": project["rtl_constraints"],
            "verification_policy": project["verification_policy"],
            "synthesis_policy": project["synthesis_policy"],
        },
        "architect_must_decide_when_unspecified": project[
            "architect_must_decide_when_unspecified"
        ],
        "provenance": {
            "user_supplied_fields": ["user_request"],
            "runtime_injected_fields": [
                "project_constraints",
                "architect_must_decide_when_unspecified",
            ],
        },
    }


def persist_intake(
    intake: Mapping[str, Any],
    *,
    run_id: str,
    output_dir: Path | None = None,
) -> Path:
    """Persist the exact Architect input for reproducibility."""

    target = output_dir or (WORKSPACE_ROOT / "specs")
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"request-{run_id}.yaml"
    path.write_text(
        yaml.safe_dump(dict(intake), sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    return path


def load_frozen_architecture(
    architecture_dir: Path | None = None,
) -> dict[str, Any]:
    """Load the complete frozen Architect artifact set deterministically."""

    architecture_dir = architecture_dir or (WORKSPACE_ROOT / "architecture")
    required = {
        "architecture_contract": architecture_dir / "architecture_contract.yaml",
        "interface_contract": architecture_dir / "interface_contract.yaml",
        "module_manifest": architecture_dir / "module_manifest.json",
        "acceptance_criteria": architecture_dir / "acceptance_criteria.yaml",
    }
    missing = [str(path) for path in required.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError(
            "Cannot load downstream context before Architect artifacts exist: "
            + ", ".join(missing)
        )

    artifacts: dict[str, Any] = {}
    for name, path in required.items():
        artifacts[name] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return artifacts


def build_rtl_context(
    *,
    user_request: str,
    architecture_dir: Path | None = None,
) -> dict[str, Any]:
    """Assemble deterministic context for the RTL Generator.

    The RTL Generator receives the original request, fixed RTL/synthesis policy,
    and frozen Architect artifacts. It does not reconstruct or reinterpret the
    user's intent independently.
    """

    project = load_project_constraints()
    return {
        "user_request": user_request.strip(),
        "fixed_rtl_constraints": project["rtl_constraints"],
        "synthesis_policy": project["synthesis_policy"],
        "frozen_architecture": load_frozen_architecture(architecture_dir),
    }


def build_verification_context(
    *,
    user_request: str,
    architecture_dir: Path | None = None,
    verification_policy_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble independent context for the Verifier Agent.

    This envelope deliberately excludes generated RTL source and RTL Generator
    output. Expected behavior is derived only from the original request, frozen
    Architect artifacts, and fixed verification policy.
    """

    request = user_request.strip()
    if not request:
        raise ValueError("User request must not be empty.")
    project = load_project_constraints()
    frozen = load_frozen_architecture(architecture_dir)
    from multigent.verifier_tool import build_architect_operation_metadata

    operation_metadata = build_architect_operation_metadata(
        frozen["architecture_contract"], frozen["interface_contract"]
    )
    return {
        "user_request": request,
        "verification_policy": resolve_verification_policy(
            project["verification_policy"], verification_policy_overrides),
        "frozen_architecture": frozen,
        "architect_operation_metadata": operation_metadata,
        # The deterministic runner currently supplies no parameter overrides.
        # This is execution setup, not an added hardware/architectural decision.
        "execution_configuration": {
            "elaboration": "declared_defaults",
            "parameter_overrides": {},
            "declared_parameter_defaults": {
                str(parameter["name"]): (parameter["default_value"]
                                         if "default_value" in parameter else parameter["value"])
                for parameter in frozen["architecture_contract"].get("parameters", [])
            },
        },
        "provenance": {
            "includes_generated_rtl": False,
            "includes_rtl_generator_output": False,
        },
    }


def resolve_verification_policy(defaults, overrides=None) -> dict[str, Any]:
    """Resolve execution policy without changing the frozen hardware contract."""
    policy = {**defaults, **(overrides or {})}
    enabled = policy.get("randomized_stimulus_enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("randomized_stimulus_enabled must be a boolean")
    if not enabled:
        policy["randomized_transactions_minimum"] = 0
    if int(policy.get("randomized_transactions_minimum", 0)) < 0:
        raise ValueError("randomized_transactions_minimum must be nonnegative")
    return policy


def refresh_verification_context(state: Mapping[str, Any], *, context_factory=None):
    """Reload frozen inputs while preserving run policy across every repair/gate."""
    from copy import deepcopy
    from multigent.verifier_tool.generation import OPTIONS_KEY

    context = (context_factory or build_verification_context)(
        user_request=state["user_request"],
        architecture_dir=Path(state.get("architecture_dir", WORKSPACE_ROOT / "architecture")))
    previous = state.get("verification_context") or {}
    if "verification_policy" in previous:
        context["verification_policy"] = resolve_verification_policy(
            context["verification_policy"], previous["verification_policy"])
    if OPTIONS_KEY in previous:
        context[OPTIONS_KEY] = deepcopy(previous[OPTIONS_KEY])
    return context
