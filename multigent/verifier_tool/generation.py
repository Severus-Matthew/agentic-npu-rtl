"""Independent generation controls and fail-closed domain composition.

These switches affect authoring, never the frozen hardware requirements or the
deterministic verification gates. No model call, qualification or pool promotion
is performed here.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence


DOMAIN_ORDER = ("protocol", "lifecycle", "operation")
OPTIONS_KEY = "verifier_generation_options"
SCOPE_KEY = "verifier_generation_scope"
CHECKPOINT_KEY = "verifier_domain_checkpoint"


class GenerationBudgetExceeded(RuntimeError):
    """No remaining structured-request budget; not a DUT or model failure."""


def parse_switch(value: object, *, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    raise ValueError(f"{name} must be on/off or a boolean, got {value!r}")


@dataclass(frozen=True)
class VerifierGenerationOptions:
    rag_enabled: bool = True
    domain_by_domain: bool = False

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if not isinstance(value, bool):
                raise ValueError(f"{name} must be a boolean")

    @classmethod
    def resolve(
        cls, *, rag_enabled: bool | None = None,
        domain_by_domain: bool | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> "VerifierGenerationOptions":
        env = os.environ if environ is None else environ
        return cls(
            rag_enabled=(parse_switch(env.get("NPU_VERIFIER_RAG_ENABLED", "on"), name="NPU_VERIFIER_RAG_ENABLED")
                         if rag_enabled is None else rag_enabled),
            domain_by_domain=(parse_switch(env.get("NPU_VERIFIER_DOMAIN_BY_DOMAIN", "off"), name="NPU_VERIFIER_DOMAIN_BY_DOMAIN")
                              if domain_by_domain is None else domain_by_domain),
        )

    @classmethod
    def from_context(cls, context: Mapping[str, Any]) -> "VerifierGenerationOptions":
        raw = context.get(OPTIONS_KEY, {})
        if not isinstance(raw, Mapping) or set(raw) - {"rag_enabled", "domain_by_domain"}:
            raise ValueError(f"Invalid {OPTIONS_KEY}")
        return cls(**raw)

    def as_dict(self) -> dict[str, bool]:
        return asdict(self)

    @property
    def tag(self) -> str:
        return f"rag-{'on' if self.rag_enabled else 'off'}__domains-{'on' if self.domain_by_domain else 'off'}"


def add_generation_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--rag", choices=("on", "off"), default=None,
                        help="Advisory feature/component retrieval; exact component reuse and validators stay enabled.")
    parser.add_argument("--domain-by-domain", choices=("on", "off"), default=None,
                        help="Generate residual protocol/lifecycle work separately, then operation/shared artifacts.")


def options_from_arguments(args: argparse.Namespace) -> VerifierGenerationOptions:
    return VerifierGenerationOptions.resolve(
        rag_enabled=None if args.rag is None else args.rag == "on",
        domain_by_domain=None if args.domain_by_domain is None else args.domain_by_domain == "on",
    )


def content_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def runtime_fingerprint() -> str:
    """Pin code, schemas, pools and role instructions, not generated evidence."""
    package = Path(__file__).resolve().parent
    repository = package.parents[1]
    files = [p for p in package.rglob("*") if p.is_file()
             and p.suffix in {".py", ".yaml", ".json"}]
    files += [repository / "multigent/agents" / name for name in ("base.py", "verifier.py")]
    files += [repository / "multigent/orchestration" / name
              for name in ("state.py", "verifier_node.py", "artifacts.py")]
    files += list((repository / "multigent/schemas").glob("verifier*.json"))
    files += [repository / "Skills/npu_multiagent_skills/skills/verifier/SKILL.md"]
    return content_hash([(str(p.relative_to(repository)), hashlib.sha256(p.read_bytes()).hexdigest())
                         for p in sorted(files) if p.is_file()])


def generation_domains(architecture: Mapping[str, Any]) -> tuple[str, ...]:
    from .extensions.authoring import extension_requests

    requested = {r["domain"] for r in extension_requests(architecture)}
    # Known protocol/lifecycle behavior is already assembled deterministically;
    # don't spend calls regenerating it. Operation also owns the shared oracle,
    # formula intents and final campaign, even when it has no residual request.
    return tuple(d for d in DOMAIN_ORDER if d in requested or d == "operation")


def scoped_architecture(architecture: Mapping[str, Any], domain: str) -> dict[str, Any]:
    from .extensions.authoring import extension_requests

    if domain not in DOMAIN_ORDER:
        raise ValueError(f"Unknown generation domain: {domain}")
    result = deepcopy(dict(architecture))
    result["verification_extensions"] = [r for r in extension_requests(architecture) if r["domain"] == domain]
    return result


def merge_domain_results(
    parts: Sequence[tuple[str, Mapping[str, Any]]], *,
    architecture: Mapping[str, Any], top_module: str,
) -> dict[str, Any]:
    """Compose immutable stage results, rejecting loss, duplication and collision."""
    from .extensions.authoring import extension_requests

    expected_domains = generation_domains(architecture)
    if tuple(d for d, _ in parts) != expected_domains:
        raise ValueError(f"Missing, duplicate or reordered domains; expected {expected_domains}")
    reference_files: list[dict[str, Any]] = []
    test_files: list[dict[str, Any]] = []
    extensions: list[dict[str, Any]] = []
    paths: set[str] = set()
    ids: set[str] = set()
    seed = None
    modules: list[str] = []
    plans = []
    for domain, part in parts:
        if part.get("status") != "VERIFICATION_READY" or part.get("architecture_conflict") is not None:
            raise ValueError(f"Cannot compose non-ready {domain} stage")
        plan = part["verification_plan"]
        if plan["top_module"] != top_module:
            raise ValueError(f"{domain} stage changed the frozen top module")
        if seed is not None and plan["seed"] != seed:
            raise ValueError("Domain stages disagree on the shared simulation seed")
        seed = plan["seed"]
        plans.append(plan)
        for field, destination in (("reference_files", reference_files), ("test_files", test_files)):
            for item in part[field]:
                path = str(item["path"])
                # Also reject basename collisions across reference/tests: both
                # directories are on the simulator Python path.
                basename = path.rsplit("/", 1)[-1]
                if basename in paths:
                    raise ValueError(f"Domain artifact collision: {basename}")
                paths.add(basename)
                destination.append(deepcopy(dict(item)))
        if domain != "operation" and part.get("operation_coverage"):
            raise ValueError(f"{domain} stage cannot author operation coverage")
        for bundle in part.get("feature_extensions", []):
            identity = str(bundle["request_id"])
            if bundle["domain"] != domain or identity in ids:
                raise ValueError(f"Cross-domain or duplicate extension: {identity}")
            ids.add(identity)
            extensions.append(deepcopy(dict(bundle)))
        for module in plan["test_modules"]:
            if module in modules:
                raise ValueError(f"Duplicate domain test module: {module}")
            modules.append(module)
    expected_ids = {str(r["id"]) for r in extension_requests(architecture)}
    if ids != expected_ids:
        raise ValueError(f"Extension composition mismatch: missing={sorted(expected_ids-ids)}, extra={sorted(ids-expected_ids)}")
    by_id = {str(b["request_id"]): b for b in extensions}
    extensions = [by_id[str(r["id"])] for r in extension_requests(architecture)]
    # The shared deterministic campaign is installed in test file zero. Keep
    # its operation-owned module first, independently of generation order.
    operation_paths = {f["path"] for f in parts[-1][1]["test_files"]}
    test_files.sort(key=lambda item: item["path"] not in operation_paths)
    modules = [str(f["path"]).rsplit("/", 1)[-1][:-3] for f in test_files]

    def union(values: Sequence[Sequence[str]]) -> list[str]:
        return list(dict.fromkeys(item for items in values for item in items))

    result = deepcopy(dict(parts[-1][1]))
    result.update(
        summary="Domain-by-domain composition: " + "; ".join(f"{d}: {p['summary']}" for d, p in parts),
        reference_files=reference_files, test_files=test_files, feature_extensions=extensions,
        known_verification_gaps=union([p["known_verification_gaps"] for _, p in parts]),
    )
    result["verification_plan"] = {
        "top_module": top_module, "test_modules": modules,
        "test_categories": union([p["test_categories"] for p in plans]),
        "randomized_test_count": sum(p["randomized_test_count"] for p in plans),
        "seed": seed, "timeout_seconds": max(p["timeout_seconds"] for p in plans),
        "regression_groups": {g: union([p["regression_groups"][g] for p in plans]) for g in ("smoke", "targeted", "full")},
        "pass_criteria": "All composed tests and the unchanged whole-contract deterministic gates must pass. " + " ".join(dict.fromkeys(p["pass_criteria"] for p in plans)),
        "protocol_assumptions": union([p["protocol_assumptions"] for p in plans]),
    }
    return result
