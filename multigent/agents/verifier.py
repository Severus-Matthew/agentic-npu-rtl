"""API-backed independent Verifier Agent.

The Verifier creates a specification-derived Python reference model and cocotb
regression environment from the original request and frozen Architect artifacts.
Generated RTL is deliberately excluded from its context. Deterministic tool nodes
later compile the RTL and execute these tests.
"""

from __future__ import annotations

import argparse
import ast
import copy
import difflib
import json
import os
from dataclasses import replace
from functools import wraps
from pathlib import Path
from typing import Any, Mapping

import yaml
from jsonschema import Draft202012Validator

from multigent.verifier_tool import (
    AUDIT_BEGIN_MARKER,
    AUDIT_END_MARKER,
    BEGIN_MARKER,
    END_MARKER,
    OperationSamplingError,
    ReviewPatchPartialFailure,
    VerifierMetadataPatchError,
    apply_operation_coverage_metadata_edits,
    automatic_campaign_support,
    build_architect_operation_metadata,
    build_feature_extension_manifest,
    build_extension_coverage_plan,
    build_interface_coverage_plan,
    canonical_operation_obligation_id,
    decode_verifier_extension_transport,
    derive_interface_coverage_seed,
    extension_bundle_schema,
    extract_operation_sampling_bindings,
    extract_stimulus_coverage_intents,
    finding_scope,
    install_contract_generated_block,
    install_pipeline_generated_annotations,
    merge_coverage_plans,
    normalize_operation_sampling_bindings,
    operation_plan_for_tests,
    render_extension_authoring_guide,
    render_requested_extension_worklist,
    render_interface_semantic_catalog,
    render_operation_coverage_catalog,
    render_operation_assertion_catalog,
    render_operation_sampling_catalog,
    render_signal_role_catalog,
    signals_with_coverage_tags,
    solver_compiled_formula_concepts,
    supported_code_owned_concepts,
    synthesize_code_owned_operation_coverage,
    synchronize_test_coverage_metadata,
    validate_frozen_operation_scope,
    validate_operation_coverage,
    validate_verifier_extension_bundles,
    with_verifier_extension_bundle_schema,
)
from multigent.intake.request_builder import WORKSPACE_ROOT, build_verification_context
from multigent.verifier_tool.orchestration.instrumentation import canonicalize_assertion_comment_aliases
from multigent.verifier_tool.generation import (
    CHECKPOINT_KEY, OPTIONS_KEY, SCOPE_KEY, GenerationBudgetExceeded, VerifierGenerationOptions,
    add_generation_arguments, content_hash, generation_domains,
    merge_domain_results, options_from_arguments, runtime_fingerprint, scoped_architecture,
)
from multigent.verifier_tool.prompt_guidance import render_assertion_reasoning_guidance
from multigent.verifier_tool.prompt_context import (
    assert_model_input_is_task_only, frozen_contract_for_prompt,
    verification_context_for_prompt, worklist_for_prompt,
    REPAIR_SOURCE_VIEW_GUIDANCE, SOURCE_COMPLETION_VIEW_GUIDANCE, repair_source_for_prompt,
    repair_runtime_evidence_for_prompt,
)
from multigent.verifier_tool.extensions.scaffolds import render_extension_scaffold_guidance
from multigent.verifier_tool.operation.stimulus.assessment import (
    render_z3_assessment_guidance,
)

from multigent.verifier_tool.tb_validation import artifact as artifact_validation
from multigent.verifier_tool.tb_validation import coverage_contract as coverage_contract_validation
from multigent.verifier_tool.tb_validation import source as source_validation
from multigent.verifier_tool.tb_validation.errors import ArtifactValidationError
from multigent.verifier_tool.tb_validation.source import _owned_python_modules

from .base import APIAgent, AgentConfig, AgentRuntimeError, SCHEMA_ROOT


VERIFIER_OUTPUT_SCHEMA = SCHEMA_ROOT / "verifier_output.schema.json"
VERIFIER_SOURCE_REPAIR_SCHEMA = SCHEMA_ROOT / "verifier_source_repair.schema.json"
VERIFIER_REVISION_PATCH_SCHEMA = SCHEMA_ROOT / "deterministic_verifier_patch.schema.json"



def _as_agent_validation(validate):
    @wraps(validate)
    def call(*args, **kwargs):
        try:
            return validate(*args, **kwargs)
        except ArtifactValidationError as exc:
            raise AgentRuntimeError(str(exc)) from exc

    return staticmethod(call)


class VerifierAgent(APIAgent):
    """Generate independent verification artifacts without reading generated RTL."""

    _normalize_owned_source_collections = _as_agent_validation(source_validation.normalize_owned_source_collections)
    _safe_python_filename = _as_agent_validation(source_validation.safe_python_filename)
    _canonical_test_module = _as_agent_validation(source_validation.canonical_test_module)
    _normalize_plan_test_modules = _as_agent_validation(source_validation.normalize_plan_test_modules)
    _validate_tool_imports = _as_agent_validation(source_validation.validate_tool_imports)
    _validate_python_content = _as_agent_validation(source_validation.validate_python_content)
    _validate_cocotb_phase_safety = _as_agent_validation(source_validation.validate_cocotb_phase_safety)
    _dut_aliases = _as_agent_validation(source_validation.resolve_dut_aliases)
    _validate_required_signal_coverage = _as_agent_validation(source_validation.validate_required_signal_coverage)
    _extract_coverage_obligations = _as_agent_validation(coverage_contract_validation.extract_coverage_obligations)
    _validate_runtime_coverage_instrumentation = _as_agent_validation(coverage_contract_validation.validate_runtime_coverage_instrumentation)
    _validate_generated_accessor_bindings = _as_agent_validation(coverage_contract_validation.validate_generated_accessor_bindings)
    _validate_operation_coverage_sampling = _as_agent_validation(coverage_contract_validation.validate_operation_coverage_sampling)
    _validate_context = _as_agent_validation(artifact_validation.validate_context)
    _z3_assessment_report = _as_agent_validation(artifact_validation.z3_assessment_report)
    _validate_prepared_result = _as_agent_validation(artifact_validation.validate_prepared_result)

    def __init__(
        self, *, model: str | None = None, api_mode: str | None = None,
        rag_enabled: bool | None = None, domain_by_domain: bool | None = None,
        max_generation_calls: int | None = None,
    ) -> None:
        super().__init__(
            AgentConfig(
                name="verifier",
                role_skill="verifier",
                model=model or os.getenv("NPU_AGENT_MODEL", "gpt-5.3-codex"),
                api_mode=api_mode or os.getenv("NPU_AGENT_API_MODE", "responses"),
            )
        )
        self.last_generated_result: dict[str, Any] | None = None
        self.generation_options = VerifierGenerationOptions.resolve(
            rag_enabled=rag_enabled, domain_by_domain=domain_by_domain,
        )
        if max_generation_calls is not None and (
            isinstance(max_generation_calls, bool) or not isinstance(max_generation_calls, int)
            or max_generation_calls < 1
        ):
            raise ValueError("max_generation_calls must be a positive integer")
        self.max_generation_calls = max_generation_calls
        self.last_generation_call_count = 0
        self.last_generation_trace: dict[str, Any] = {}
        self.last_domain_checkpoint: dict[str, Any] | None = None

    def _generation_request(self, *, stage: str, **kwargs: Any) -> dict[str, Any]:
        if self.max_generation_calls is not None:
            if self.config.structured_attempts != 1:
                raise AgentRuntimeError("A bounded generation budget requires structured_attempts=1")
            if self.last_generation_call_count >= self.max_generation_calls:
                raise GenerationBudgetExceeded("Verifier generation call budget exhausted; no additional API call was made")
        self.last_generation_call_count += 1
        event = {
            "stage": stage, "status": "STARTED",
            "prompt_sha256": content_hash(kwargs["task"]),
            "structured_attempts_limit": self.config.structured_attempts,
        }
        self.last_generation_trace["calls"].append(event)
        try:
            result = self.run_structured(**kwargs)
        except Exception as exc:
            event.update(status="REQUEST_FAILED", error_type=type(exc).__name__)
            raise
        event.update(status="RESPONSE_RECEIVED", result_sha256=content_hash(result))
        return result

    def run(
        self, context: Mapping[str, Any], *, workspace_dir: Path | None = None,
        run_id: str = "manual",
    ) -> dict[str, Any]:
        self.last_generation_call_count = 0
        self.last_generated_result = None
        self.last_domain_checkpoint = None
        self._validate_context(context)
        prepared = dict(context)
        prepared[OPTIONS_KEY] = self.generation_options.as_dict()
        if CHECKPOINT_KEY in prepared and not self.generation_options.domain_by_domain:
            raise AgentRuntimeError("A domain checkpoint cannot be resumed with domain-by-domain OFF")
        self.last_generation_call_count = 0
        self.last_domain_checkpoint = None
        self.last_generation_trace = {
            "schema_version": 1, "run_id": run_id,
            "options": self.generation_options.as_dict(),
            "model": self.config.model, "api_mode": self.config.api_mode,
            "frozen_contract_sha256": content_hash(context["frozen_architecture"]),
            "implementation_sha256": runtime_fingerprint(),
            "max_generation_calls": self.max_generation_calls,
            "status": "IN_PROGRESS", "calls": [], "domains": [],
        }
        try:
            result = self._run(prepared, workspace_dir=workspace_dir, run_id=run_id)
            self.last_generation_trace["status"] = result["status"]
            self.last_generation_trace["validated_result_sha256"] = content_hash(result)
            return result
        except Exception as exc:
            self.last_generation_trace.update(status="FAILED", error_type=type(exc).__name__, diagnostic=str(exc))
            raise
        finally:
            # Audit data is separate from the strict model-output schema. A
            # received response or valid domain fragment is never a final PASS.
            self.last_generation_trace["structured_calls"] = self.last_generation_call_count
            directory = (workspace_dir or WORKSPACE_ROOT) / "verification"
            directory.mkdir(parents=True, exist_ok=True)
            safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in run_id)
            payload = json.dumps(self.last_generation_trace, indent=2) + "\n"
            (directory / "generation_execution.json").write_text(payload, encoding="utf-8")
            (directory / f"generation_execution-{safe_id}.json").write_text(payload, encoding="utf-8")
            if self.last_domain_checkpoint is not None:
                (directory / f"domain_checkpoint-{safe_id}.json").write_text(
                    json.dumps(self.last_domain_checkpoint, indent=2) + "\n", encoding="utf-8",
                )

    def load_instructions(self) -> str:
        if not self.role_skill_path.is_file():
            raise FileNotFoundError(self.role_skill_path)
        return "# INDEPENDENT VERIFIER TECHNICAL SKILL\n\n" + self.role_skill_path.read_text(encoding="utf-8") + "\n"

    def build_prompt(self, task: str) -> str:
        prompt = super().build_prompt(task)
        try:
            assert_model_input_is_task_only(prompt)
        except ValueError as exc:
            raise AgentRuntimeError(str(exc)) from exc
        return prompt

    def load_output_schema(self, schema_path: Path) -> dict[str, Any]:
        schema = super().load_output_schema(schema_path)
        if schema_path.resolve() in {
            VERIFIER_OUTPUT_SCHEMA.resolve(),
            VERIFIER_SOURCE_REPAIR_SCHEMA.resolve(),
        }:
            schema = with_verifier_extension_bundle_schema(schema)
            if schema_path.resolve() == VERIFIER_SOURCE_REPAIR_SCHEMA.resolve():
                bundles = schema["properties"]["feature_extensions"]
                schema["properties"]["feature_extensions"] = {
                    "anyOf": [{"type": "null"}, bundles],
                    "description": "null preserves previous bundles in this source-only patch; a nonempty array replaces the complete bundle set. Legacy [] also means no bundle updates, never deletion of frozen requests.",
                }
            return schema
        return schema

    def _run(
        self,
        context: Mapping[str, Any],
        *,
        workspace_dir: Path | None = None,
        run_id: str = "manual",
    ) -> dict[str, Any]:
        self._validate_context(context)
        root = workspace_dir or WORKSPACE_ROOT
        reference_dir = root / "reference"
        tests_dir = root / "tests"
        verification_dir = root / "verification"
        for directory in (reference_dir, tests_dir, verification_dir):
            directory.mkdir(parents=True, exist_ok=True)

        self.last_generated_result = None
        self.last_addressed_findings = None
        review_draft = self._review_patch_draft(context)
        draft = self._source_repair_draft(context)
        if review_draft is not None:
            # Assertion/coverage review corrections preserve the accepted oracle,
            # metadata and unaffected TB source.  The model returns only exact
            # local source substitutions; deterministic validation still checks
            # the complete reconstructed verifier result below.
            self.last_generated_result = review_draft
            revision = self._generation_request(
                stage="integration_patch",
                task=self._build_review_patch_task(context, review_draft),
                schema_path=VERIFIER_REVISION_PATCH_SCHEMA,
                log_name=f"verifier-{run_id}.json",
            )
            safe_run_id = "".join(
                char if char.isalnum() or char in {"-", "_"} else "_"
                for char in run_id
            )
            (verification_dir / f"verifier_revision_patch-{safe_run_id}.json").write_text(
                json.dumps(revision, indent=2) + "\n", encoding="utf-8"
            )
            try:
                result = self._apply_review_patch(context, review_draft, revision)
            except ReviewPatchPartialFailure as exc:
                # Keep whatever edits genuinely applied so the next retry only
                # has to cover the findings still outstanding, not redo work
                # a prior attempt in this same review round already got right.
                self.last_generated_result = exc.partial_result
                self.last_addressed_findings = exc.addressed_findings
                raise
            if result.get("status") == "VERIFICATION_READY":
                # The local patch round itself completed even if the subsequent
                # whole-artifact semantic validator exposes a different defect.
                # Preserve that distinction so orchestration starts a fresh
                # finding round instead of asking the model to replay edits that
                # are already present in this reconstructed draft.
                review = self._patch_review(context) or {}
                findings, _, _ = finding_scope(review)
                self.last_addressed_findings = set(range(len(findings)))
        elif draft is None and self.generation_options.domain_by_domain:
            result = self._generate_by_domain(context, run_id=run_id)
        elif draft is None:
            result = self._generation_request(
                stage="joint",
                task=self._build_task(context),
                schema_path=VERIFIER_OUTPUT_SCHEMA,
                log_name=f"verifier-{run_id}.json",
            )
        else:
            # This replaces one normal, counted graph correction; it does not
            # make an extra hidden generation/retry call. Reuse valid metadata
            # so the model can spend its response on executable function bodies.
            self.last_generated_result = draft
            sources = self._generation_request(
                stage="integration_source_repair",
                task=self._build_source_repair_task(context, draft),
                schema_path=VERIFIER_SOURCE_REPAIR_SCHEMA,
                log_name=f"verifier-{run_id}.json",
            )
            result = self._merge_source_repair(draft, sources)
        result = decode_verifier_extension_transport(result)
        result = self._normalize_owned_source_collections(result)
        # Keep a schema-valid draft available even when deterministic semantic
        # validation rejects it. The graph can return this verifier-owned source to
        # the same role for a targeted correction without repeating the code-owned
        # generated protocol block in the LLM prompt.
        self.last_generated_result = dict(result)
        return self.persist_validated_result(
            result=result, context=context, root=root
        )

    def _validate_domain_part(
        self, domain: str, part: dict[str, Any], context: Mapping[str, Any],
    ) -> None:
        # Resumed fragments did not just pass through run_structured. Recheck
        # the canonical schema as well as source semantics before trusting them.
        schema = super().load_output_schema(VERIFIER_OUTPUT_SCHEMA)
        schema["properties"]["feature_extensions"] = {"type": "array", "items": extension_bundle_schema()}
        schema["required"] = [*schema["required"], "feature_extensions"]
        errors = sorted(Draft202012Validator(schema).iter_errors(part), key=lambda e: str(e.absolute_path))
        if errors:
            raise AgentRuntimeError(f"Invalid {domain} fragment schema: " + "; ".join(e.message for e in errors))
        if part.get("status") != "VERIFICATION_READY" or part.get("architecture_conflict") is not None:
            raise AgentRuntimeError(f"Non-ready {domain} fragment cannot be composed")
        if domain != "operation" and part.get("operation_coverage"):
            raise AgentRuntimeError(f"{domain} stage must leave operation_coverage empty")
        if domain == "operation":
            self._z3_assessment_report(part, context)
        filenames: set[str] = set()
        for field, owner in (("reference_files", "reference"), ("test_files", "tests")):
            for item in part[field]:
                filename = self._safe_python_filename(item["path"], owned_root=owner)
                prefix = f"test_{domain}_" if owner == "tests" else f"{domain}_"
                if not filename.startswith(prefix) or filename in filenames:
                    raise AgentRuntimeError(f"{domain} artifact requires a unique {prefix} filename: {filename}")
                filenames.add(filename)
                self._validate_python_content(
                    filename, item["content"], cocotb_required=False,
                    cocotb_forbidden=(owner == "reference"),
                    owned_sources=_owned_python_modules(part),
                )
        # A supported operation's raw module may be metadata-only: the tool
        # installs the executable baseline. Validate that prepared copy, without
        # copying generated blocks into immutable model-authored fragments.
        checked = self._with_contract_generated_blocks(part, context) if domain == "operation" else part
        for item in checked["test_files"]:
            self._validate_python_content(item["path"], item["content"], cocotb_required=True, owned_sources=_owned_python_modules(checked))
        self._validate_cocotb_phase_safety([
            f["content"] for field in ("test_files", "reference_files") for f in checked[field]
        ])
        plan = part["verification_plan"]
        self._normalize_plan_test_modules(plan)
        expected = {self._canonical_test_module(f["path"]) for f in part["test_files"]}
        if set(plan["test_modules"]) != expected or len(plan["test_modules"]) != len(expected):
            raise AgentRuntimeError(f"{domain} plan must list exactly its own test modules")
        if plan["top_module"] != context["frozen_architecture"]["module_manifest"]["top"]:
            raise AgentRuntimeError(f"{domain} stage changed the frozen top module")
        errors = validate_verifier_extension_bundles(
            scoped_architecture(context["frozen_architecture"]["architecture_contract"], domain),
            part.get("feature_extensions", []),
            source_files=[*checked["reference_files"], *checked["test_files"]],
            interface=context["frozen_architecture"]["interface_contract"],
            require_runtime_evidence=True,
        )
        if errors:
            raise AgentRuntimeError("Invalid domain extension fragment: " + "; ".join(errors))

    def _generate_by_domain(self, context: Mapping[str, Any], *, run_id: str) -> dict[str, Any]:
        architecture = context["frozen_architecture"]["architecture_contract"]
        domains = generation_domains(architecture)
        identity = {
            "frozen_contract_sha256": content_hash(context["frozen_architecture"]),
            "implementation_sha256": self.last_generation_trace["implementation_sha256"],
            "options": self.generation_options.as_dict(),
            "model": self.config.model, "api_mode": self.config.api_mode,
        }
        checkpoint = copy.deepcopy(context.get(CHECKPOINT_KEY, {}))
        if checkpoint and any(checkpoint.get(k) != v for k, v in identity.items()):
            raise AgentRuntimeError("Domain checkpoint contract, options or model changed; start a fresh run")
        completed = checkpoint.get("completed", [])
        if not isinstance(completed, list) or [p.get("domain") for p in completed] != list(domains[:len(completed)]):
            raise AgentRuntimeError("Invalid or reordered domain checkpoint")
        parts: list[tuple[str, Mapping[str, Any]]] = []
        for entry in completed:
            domain, part = entry["domain"], entry["result"]
            if entry.get("sha256") != content_hash(part):
                raise AgentRuntimeError("Domain checkpoint artifact hash mismatch")
            self._validate_domain_part(domain, part, context)
            parts.append((domain, part))
            self.last_generation_trace["domains"].append({"domain": domain, "status": "RESUMED_VALID_FRAGMENT", "sha256": content_hash(part)})
        for domain in domains[len(completed):]:
            stage_context = copy.deepcopy(dict(context))
            stage_context.pop(CHECKPOINT_KEY, None)
            stage_context[SCOPE_KEY] = {"domain": domain}
            shared_seed = parts[0][1]["verification_plan"]["seed"] if parts else None
            repair = checkpoint.get("candidate") if checkpoint.get("pending_domain") == domain else None
            stage_instructions = f"""DOMAIN-BY-DOMAIN GENERATION: {domain}
The complete frozen hardware contract below is unchanged. This response is only a
{domain} fragment, NOT a whole-contract PASS. Generate only the extension requests
in this stage's exact worklist. Other domains are pending or already immutable.
Use reference/{domain}_*.py and tests/test_{domain}_*.py filenames exclusively.
Your plan must list exactly your own modules. Do not rewrite another domain.
Only operation may emit operation_coverage; other stages must emit []. The
operation stage also supplies the shared reference model and code-owned/formula
campaign. Supported protocol/lifecycle checks remain deterministically assembled.
Every non-operation test must independently start its clock, reset and activate
the real DUT as required; it cannot rely on another test's execution or state.
Shared seed: {shared_seed if shared_seed is not None else 'choose one nonnegative seed; later stages must preserve it'}.
Global requirements described below apply to the final composition, not to this
fragment in isolation. Keep all output-schema fields, using empty arrays where
another domain owns the work. Do not report other pending domains as gaps.
"""
            if repair is not None:
                stage_instructions += "\nRepair only this rejected fragment using these deterministic findings:\n" + json.dumps({"findings": checkpoint.get("findings", []), "previous_fragment": repair}) + "\n"
            self.last_domain_checkpoint = {
                **identity, "completed": copy.deepcopy(completed),
                "pending_domain": domain, "candidate": None, "findings": [],
            }
            event = {"domain": domain, "status": "IN_PROGRESS"}
            self.last_generation_trace["domains"].append(event)
            try:
                raw = self._generation_request(
                    stage=domain, task=stage_instructions + "\n" + self._build_task(stage_context),
                    schema_path=VERIFIER_OUTPUT_SCHEMA,
                    log_name=f"verifier-{run_id}-domain-{domain}.json",
                )
                part = self._normalize_owned_source_collections(decode_verifier_extension_transport(raw))
                if part.get("status") == "ARCHITECTURE_CONFLICT":
                    # A real conflict terminates the entire generation. Never
                    # combine preceding fragments into a partial ready result.
                    self.last_domain_checkpoint = None
                    event["status"] = "ARCHITECTURE_CONFLICT"
                    return part
                self.last_domain_checkpoint["candidate"] = copy.deepcopy(part)
                self._validate_domain_part(domain, part, context)
                if shared_seed is not None and part["verification_plan"]["seed"] != shared_seed:
                    raise AgentRuntimeError("Domain stage changed the shared simulation seed")
            except Exception as exc:
                event.update(status="REJECTED_OR_INCOMPLETE", diagnostic=str(exc))
                self.last_domain_checkpoint["findings"] = [str(exc)]
                raise
            event.update(status="VALID_FRAGMENT_NOT_FINAL_PASS", sha256=content_hash(part))
            completed.append({"domain": domain, "result": part, "sha256": content_hash(part)})
            parts.append((domain, part))
            checkpoint = {}  # A rejected candidate belongs to one stage only.
        try:
            result = merge_domain_results(
                parts, architecture=architecture,
                top_module=context["frozen_architecture"]["module_manifest"]["top"],
            )
        except ValueError as exc:
            raise AgentRuntimeError(str(exc)) from exc
        self.last_domain_checkpoint = None
        return result

    @staticmethod
    def _patch_review(context: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """Return the one deterministic local-repair request, including old state."""

        for key in ("deterministic_validation_review", "assertion_definition_review"):
            review = context.get(key)
            if isinstance(review, Mapping):
                return review
        return None

    @staticmethod
    def _review_patch_draft(context: Mapping[str, Any]) -> dict[str, Any] | None:
        review = VerifierAgent._patch_review(context)
        if not isinstance(review, Mapping):
            return None
        if VerifierAgent._requires_full_artifact_repair(review):
            return None
        draft = review.get("previous_verifier_output")
        if not isinstance(draft, Mapping) or draft.get("status") != "VERIFICATION_READY":
            return None
        if not draft.get("reference_files") or not draft.get("test_files"):
            return None
        return copy.deepcopy(dict(draft))

    @staticmethod
    def _requires_full_artifact_repair(review: Mapping[str, Any]) -> bool:
        # These artifact fields are outside the Python-source/coverage-leaf patch
        # ABI. Regeneration uses the same one counted request, not a hidden retry.
        messages = [str(review.get('validator_error', ''))]
        already = set(review.get('already_addressed_findings', []))
        messages.extend(str(item.get('evidence', '')) for index, item in enumerate(review.get('findings', []))
                        if index not in already and isinstance(item, Mapping))
        return any('verification_plan' in message or 'Verification plan top=' in message or 'full regression group' in message
                   or 'randomized_test_count=' in message or 'timeout_seconds=' in message
                   for message in messages)

    @classmethod
    def _apply_review_patch(
        cls,
        context: Mapping[str, Any],
        draft: Mapping[str, Any],
        revision: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Apply exact, local verifier-owned source edits to a complete draft."""

        result = copy.deepcopy(dict(draft))
        status = revision.get("status")
        patches = list(revision.get("patches", []))
        metadata_edits = list(revision.get("metadata_edits", []))
        stimulus_intent_edits = list(revision.get("stimulus_intent_edits", []))
        conflict = revision.get("architecture_conflict")
        if status == "ARCHITECTURE_CONFLICT":
            if patches or metadata_edits or stimulus_intent_edits or not isinstance(conflict, Mapping):
                raise AgentRuntimeError(
                    "Verifier patch ARCHITECTURE_CONFLICT needs structured evidence and no edits"
                )
            result["status"] = "ARCHITECTURE_CONFLICT"
            result["summary"] = str(revision.get("summary", ""))
            result["architecture_conflict"] = copy.deepcopy(dict(conflict))
            result["known_verification_gaps"] = list(
                revision.get("known_verification_gaps", [])
            )
            result["reference_files"] = []
            result["test_files"] = []
            return result
        if (
            status != "PATCH_READY"
            or conflict is not None
            or not (patches or metadata_edits or stimulus_intent_edits)
        ):
            raise AgentRuntimeError(
                "Verifier review correction requires PATCH_READY, local edits, and no architecture conflict"
            )

        review = cls._patch_review(context) or {}
        findings, already_addressed, expected_findings = finding_scope(review)
        # A prior retry in this same review round may have already applied real
        # edits for some findings; only the remainder must be covered now.
        addressed_findings: set[int] = set()

        files: dict[str, dict[str, Any]] = {}
        for field, owner in (("reference_files", "reference"), ("test_files", "tests")):
            for item in result[field]:
                filename = cls._safe_python_filename(str(item["path"]), owned_root=owner)
                files[f"{owner}/{filename}"] = item

        # Collect every rejected patch instead of stopping at the first one: a
        # single-turn multi-patch response commonly has more than one defect
        # (e.g. several no-op patches), and reporting only the first forces one
        # wasted retry per defect instead of fixing them all in the next turn.
        patch_errors: list[str] = []
        # Every anchor/line in one model response refers to the supplied draft.
        # Resolve against that immutable input, then apply disjoint edits from
        # the end; earlier insertions must not invalidate later coordinates.
        planned_source_edits: dict[str, list[tuple[int,int,str]]] = {}
        active_source_findings: dict[int,set[int]] = {}
        accepted_source_patches: set[int] = set()
        for index, patch in enumerate(patches):
            finding_indices = set(patch.get("finding_indices", []))
            if (
                finding_indices
                and finding_indices <= already_addressed
                and not (finding_indices - set(range(len(findings))))
            ):
                # The prior attempt already applied these findings to the draft.
                # Ignore stale replays (including no-ops/old anchors) instead of
                # rejecting the genuinely new patches in the same response.
                continue
            active_source_findings[index]=finding_indices & expected_findings
            raw_path = str(patch.get("path", ""))
            parts = Path(raw_path).parts
            if len(parts) != 2 or parts[0] not in {"reference", "tests"}:
                patch_errors.append(
                    f"patch {index} path must be reference/<file>.py or tests/<file>.py"
                )
                continue
            owner = parts[0]
            filename = cls._safe_python_filename(raw_path, owned_root=owner)
            path = f"{owner}/{filename}"
            if path not in files:
                patch_errors.append(f"patch {index} references unknown file {path!r}")
                continue
            old_text = str(patch.get("old_text", ""))
            new_text = str(patch.get("new_text", ""))
            occurrence_line = patch.get("occurrence_line")
            if occurrence_line is not None and (
                isinstance(occurrence_line, bool)
                or not isinstance(occurrence_line, int)
                or occurrence_line < 1
            ):
                patch_errors.append(
                    f"patch {index} occurrence_line must be null or a positive one-based integer"
                )
                continue
            if not old_text or old_text == new_text:
                patch_errors.append(
                    f"patch {index} (finding_indices={sorted(patch.get('finding_indices', []))}) "
                    "must make a non-empty exact substitution, not a no-op"
                )
                continue
            content = str(files[path]["content"])
            whole_file_append = (
                old_text == content
                and new_text.startswith(old_text)
                and len(new_text) > len(old_text)
                and any(
                    marker in str(finding.get("evidence", "")).lower()
                    for finding in findings
                    for marker in ("no executable", "incomplete", "truncated")
                )
            )
            invalid_python_replacement = False
            if old_text == content:
                try:
                    ast.parse(content, filename=path)
                except SyntaxError:
                    invalid_python_replacement = True
            if (
                old_text.strip() == content.strip()
                and not whole_file_append
                and not invalid_python_replacement
            ):
                patch_errors.append(
                    f"patch {index} attempts to replace the entire file; use local edits"
                )
                continue
            starts: list[int] = []
            search_start = content.find(old_text)
            while search_start != -1:
                starts.append(search_start)
                search_start = content.find(old_text, search_start + 1)
            if owner == "tests" and starts:
                editable_starts = [offset for offset in starts
                    if not cls._patch_touches_generated_block(
                        content, old_text, new_text=new_text, start=offset)]
                if not editable_starts:
                    patch_errors.append(f"patch {index} may not edit pipeline-generated TB blocks")
                    continue
                # Omitted implementations are not editable anchor candidates.
                # A hidden identical helper must not make a visible anchor ambiguous.
                starts = editable_starts
            occurrences = len(starts)
            selected_start: int | None = None
            if occurrences == 0:
                patch_errors.append(
                    f"patch {index} {cls._describe_patch_mismatch(old_text, content, path, occurrences, occurrence_starts=starts)}"
                )
                continue
            if occurrences == 1:
                selected_start = starts[0]
                actual_line = content.count("\n", 0, selected_start) + 1
                if occurrence_line is not None and occurrence_line != actual_line:
                    patch_errors.append(
                        f"patch {index} occurrence_line={occurrence_line} does not match "
                        f"the unique old_text start line {actual_line} in {path}; use null "
                        "for a unique old_text or copy the exact reported line"
                    )
                    continue
            elif occurrence_line is None:
                patch_errors.append(
                    f"patch {index} {cls._describe_patch_mismatch(old_text, content, path, occurrences, occurrence_starts=starts)}"
                )
                continue
            else:
                matching_starts = [
                    start for start in starts
                    if content.count("\n", 0, start) + 1 == occurrence_line
                ]
                if len(matching_starts) != 1:
                    available = [content.count("\n", 0, start) + 1 for start in starts]
                    patch_errors.append(
                        f"patch {index} occurrence_line={occurrence_line} does not select "
                        f"exactly one identical old_text in {path}; available start "
                        f"lines={available}"
                    )
                    continue
                selected_start = matching_starts[0]
            assert selected_start is not None
            if owner == "tests" and cls._patch_touches_generated_block(
                content, old_text, new_text=new_text, start=selected_start
            ):
                patch_errors.append(f"patch {index} may not edit pipeline-generated TB blocks")
                continue
            truly_unknown = finding_indices - set(range(len(findings)))
            usable = finding_indices & expected_findings
            if not finding_indices or truly_unknown:
                # A patch naming only already-addressed findings is still a real,
                # non-no-op edit and is applied below like any other; it just adds
                # nothing new to addressed_findings. Rejecting it outright would
                # block the model from genuinely refining a finding it already
                # patched earlier in this same round. Only reject a genuinely
                # empty or out-of-range finding_indices list.
                patch_errors.append(
                    f"patch {index} has invalid finding_indices={sorted(finding_indices)}"
                )
                continue
            end=selected_start+len(old_text)
            if any(selected_start<prior_end and prior_start<end
                   for prior_start,prior_end,_ in planned_source_edits.get(path,[])):
                patch_errors.append(f"patch {index} overlaps another source patch in {path}; use disjoint anchors in the supplied draft")
                continue
            addressed_findings.update(usable)
            planned_source_edits.setdefault(path,[]).append((selected_start,end,new_text))
            accepted_source_patches.add(index)

        for path,edits in planned_source_edits.items():
            content=str(files[path]['content'])
            for start,end,replacement in sorted(edits,reverse=True):
                content=content[:start]+replacement+content[end:]
            files[path]['content']=content

        # STIMULUS_COVERAGE_INTENTS is re-derived and re-rendered by the pipeline
        # at persist time (see _with_contract_generated_blocks), so a raw source
        # patch there is always rejected as an edit to a pipeline-generated block.
        # This is the sanctioned structured path to add a new declared intent: it
        # only appends here, and the persist step regenerates the audited block
        # and its # STIMULUS comment once a matching _contract_record_checked_
        # stimulus(..., label=...) call exists in the patched body above.
        for index, edit in enumerate(stimulus_intent_edits):
            finding_indices = set(edit.get("finding_indices", []))
            if (
                finding_indices
                and finding_indices <= already_addressed
                and not (finding_indices - set(range(len(findings))))
            ):
                continue
            op = edit.get("op")
            if op not in {"add", "add_targets"}:
                patch_errors.append(f"stimulus intent edit {index} must use op 'add' or 'add_targets'")
                continue
            label = str(edit.get("label", "")).strip()
            targets = [str(t) for t in edit.get("targets", [])]
            if not label or not targets:
                patch_errors.append(
                    f"stimulus intent edit {index} needs a non-empty label and targets"
                )
                continue
            truly_unknown = finding_indices - set(range(len(findings)))
            usable = finding_indices & expected_findings
            if not finding_indices or truly_unknown or not usable:
                stale = finding_indices & already_addressed
                patch_errors.append(
                    f"stimulus intent edit {index} has invalid finding_indices={sorted(finding_indices)}"
                    + (f" (already addressed in a prior retry: {sorted(stale)})" if stale else "")
                )
                continue
            target_path = next(
                (
                    path for path, item in files.items()
                    if path.startswith("tests/")
                    and "STIMULUS_COVERAGE_INTENTS" in str(item["content"])
                ),
                None,
            )
            if target_path is None:
                patch_errors.append(
                    f"stimulus intent edit {index} found no STIMULUS_COVERAGE_INTENTS declaration"
                )
                continue
            content = str(files[target_path]["content"])
            try:
                current_intents = extract_stimulus_coverage_intents(content)
            except ValueError as exc:
                patch_errors.append(f"stimulus intent edit {index}: {exc}")
                continue
            existing = next((item for item in current_intents if item["label"] == label), None)
            if op == "add":
                if existing is not None:
                    patch_errors.append(
                        f"stimulus intent edit {index} label {label!r} is already declared; "
                        "use op 'add_targets' to widen its existing targets instead"
                    )
                    continue
                updated_intents = current_intents + [{"label": label, "targets": targets}]
            else:
                if existing is None:
                    patch_errors.append(
                        f"stimulus intent edit {index} label {label!r} is not declared; "
                        "use op 'add' to declare it as a new intent instead"
                    )
                    continue
                merged_targets = list(existing["targets"])
                merged_targets += [t for t in targets if t not in merged_targets]
                if merged_targets == existing["targets"]:
                    patch_errors.append(
                        f"stimulus intent edit {index} adds no new target to {label!r}; "
                        "every listed target is already present"
                    )
                    continue
                updated_intents = [
                    {"label": label, "targets": merged_targets} if item["label"] == label else item
                    for item in current_intents
                ]
            tree = ast.parse(content)
            declaration = next(
                (
                    node for node in tree.body
                    if (
                        isinstance(node, ast.Assign)
                        and any(
                            isinstance(target, ast.Name)
                            and target.id == "STIMULUS_COVERAGE_INTENTS"
                            for target in node.targets
                        )
                    )
                    or (
                        isinstance(node, ast.AnnAssign)
                        and isinstance(node.target, ast.Name)
                        and node.target.id == "STIMULUS_COVERAGE_INTENTS"
                    )
                ),
                None,
            )
            if declaration is None:
                patch_errors.append(
                    f"stimulus intent edit {index} found no STIMULUS_COVERAGE_INTENTS assignment"
                )
                continue
            lines = content.splitlines()
            lines[declaration.lineno - 1 : declaration.end_lineno] = [
                f"STIMULUS_COVERAGE_INTENTS = {updated_intents!r}"
            ]
            files[target_path]["content"] = "\n".join(lines) + "\n"
            addressed_findings.update(usable)
        if patch_errors:
            # One valid edit does not finish a finding when another edit for
            # that same finding was rejected. Retain valid source changes, but
            # keep the incomplete finding open for the next bounded repair.
            incomplete=set().union(*(indices for index,indices in active_source_findings.items()
                                     if index not in accepted_source_patches))
            addressed_findings.difference_update(incomplete)
            raise ReviewPatchPartialFailure(
                "Verifier source patches rejected: " + "; ".join(patch_errors),
                partial_result=result,
                addressed_findings=already_addressed | addressed_findings,
            )

        metadata_finding_indices: set[int] = set()
        active_metadata_edits = []
        for index, edit in enumerate(metadata_edits):
            finding_indices = set(edit.get("finding_indices", []))
            if (
                finding_indices
                and finding_indices <= already_addressed
                and not (finding_indices - set(range(len(findings))))
            ):
                continue
            truly_unknown = finding_indices - set(range(len(findings)))
            usable = finding_indices & expected_findings
            if not finding_indices or truly_unknown:
                # As with patches: an edit naming only already-addressed findings
                # is a legitimate refinement, not an error; only reject a genuinely
                # empty or out-of-range finding_indices list.
                raise ReviewPatchPartialFailure(
                    f"Verifier metadata edit {index} has invalid finding_indices={sorted(finding_indices)}",
                    partial_result=result,
                    addressed_findings=already_addressed | addressed_findings,
                )
            metadata_finding_indices.update(usable)
            active_metadata_edits.append(edit)
        try:
            apply_operation_coverage_metadata_edits(
                result["operation_coverage"], active_metadata_edits,
            )
        except VerifierMetadataPatchError as exc:
            # Edits before the failing one may already be applied in-place above;
            # do not credit any metadata finding as addressed for this attempt.
            raise ReviewPatchPartialFailure(
                f"Invalid Verifier metadata edit: {exc}",
                partial_result=result,
                addressed_findings=already_addressed | addressed_findings,
            ) from exc
        addressed_findings.update(metadata_finding_indices)

        if addressed_findings != expected_findings:
            raise ReviewPatchPartialFailure(
                "Verifier source patches must address every review finding; "
                f"missing={sorted(expected_findings - addressed_findings)}",
                partial_result=result,
                addressed_findings=already_addressed | addressed_findings,
            )
        result["status"] = "VERIFICATION_READY"
        result["summary"] = str(revision.get("summary", ""))
        result["architecture_conflict"] = None
        result["known_verification_gaps"] = list(
            revision.get("known_verification_gaps", [])
        )
        return result

    @staticmethod
    def _patch_touches_generated_block(
        content: str,
        old_text: str,
        *,
        new_text: str | None = None,
        start: int | None = None,
    ) -> bool:
        start = content.index(old_text) if start is None else start
        stop = start + len(old_text)
        for begin_marker, end_marker in (
            (BEGIN_MARKER, END_MARKER),
            (AUDIT_BEGIN_MARKER, AUDIT_END_MARKER),
        ):
            begin = content.find(begin_marker)
            end = content.find(end_marker)
            if begin < 0 or end < begin:
                continue
            end += len(end_marker)
            if start < end and stop > begin:
                # Permit one narrowly scoped insertion immediately before a
                # generated block when the patch uses the begin marker only as
                # an exact boundary anchor and preserves that marker verbatim.
                # This gives missing extension symbols a safe authored region
                # without allowing a single generated byte to change.
                if new_text is not None and start < begin:
                    protected_suffix = content[begin:stop]
                    if (
                        protected_suffix.startswith(begin_marker)
                        and not protected_suffix[len(begin_marker):].strip()
                        and old_text.endswith(protected_suffix)
                        and new_text.endswith(protected_suffix)
                        and new_text.count(begin_marker) == 1
                    ):
                        continue
                if (
                    new_text is not None
                    and start == end - len(end_marker)
                    and stop > end
                    and old_text.startswith(end_marker)
                    and new_text.startswith(end_marker)
                ):
                    continue
                return True
        return False

    @staticmethod
    def _describe_patch_mismatch(old_text: str, content: str, path: str, occurrences: int,
                                 *, occurrence_starts: list[int] | None = None) -> str:
        """Give the next attempt concrete evidence instead of just a count.

        LLMs are unreliable at exact substring counting/matching over long
        files; re-asking the same model to "double check" its own old_text is
        just another fallible guess. Instead, compute the precise mismatch
        deterministically here so the next revision gets an anchor it can
        actually fix, not just a bare number.
        """

        def line_of(offset: int) -> int:
            return content.count("\n", 0, offset) + 1

        if occurrences == 0:
            matcher = difflib.SequenceMatcher(None, content, old_text, autojunk=False)
            match = matcher.find_longest_match(0, len(content), 0, len(old_text))
            if match.size == 0:
                return (
                    f"old_text was not found anywhere in {path} (0 characters of it "
                    "match); this is not a small anchor mismatch, re-copy old_text "
                    "directly from the supplied file content"
                )
            matched = old_text[match.b : match.b + match.size]
            expected_next = old_text[match.b + match.size : match.b + match.size + 40]
            actual_next = content[match.a + match.size : match.a + match.size + 40]
            return (
                f"old_text must occur exactly once in {path}; found 0. The longest "
                f"part of old_text that does match starts at line {line_of(match.a)}: "
                f"{matched[-60:]!r}. Right after that point old_text expects "
                f"{expected_next!r} but the file actually has {actual_next!r} there — "
                "copy old_text from the file exactly from that point on (check "
                "whitespace, quotes, and whether a prior edit in this same batch "
                "already changed this region)"
            )
        starts = occurrence_starts
        if starts is None:
            starts = []
            start = content.find(old_text)
            while start != -1:
                starts.append(start)
                start = content.find(old_text, start + 1)
        locations = ", ".join(f"line {line_of(s)}" for s in starts)
        return (
            f"old_text must occur exactly once in {path}; found {occurrences} "
            f"identical occurrences ({locations}). Either widen old_text with unique "
            "surrounding context, or keep this exact local old_text and set "
            "occurrence_line to the exact one-based start line of the ONE occurrence "
            "you mean. Do not guess a different label or add a placeholder call"
        )

    @staticmethod
    def _assertion_prompt_guidance(context: Mapping[str, Any], *, draft=None) -> str:
        scope = context.get(SCOPE_KEY, {})
        if not isinstance(scope, Mapping):
            raise ValueError("Verifier generation scope must be a mapping")
        domain = scope.get("domain")
        sections = [
            render_assertion_reasoning_guidance(domain=domain),
            render_extension_scaffold_guidance(domain=domain),
        ]
        if context.get("verification_policy", {}).get("randomized_stimulus_enabled") is False:
            sections.append("RUN POLICY: Randomized stimulus is disabled. This overrides general "
                "random-input examples below. Set verification_plan.randomized_test_count=0. "
                "Use directed or solver-generated inputs and deliberate timing scenarios only; "
                "do not generate random values or random timing, even with a fixed seed. "
                "Preserve this policy during every repair.")
        from multigent.verifier_tool.orchestration.python_preflight import render_tool_import_guidance
        sections.append(render_tool_import_guidance())
        from multigent.verifier_tool.components.local import render_component_extension_guidance
        from multigent.verifier_tool.components.observation import render_observation_adapter_guidance
        sections.append(render_component_extension_guidance())
        if domain in (None, 'operation'):
            sections.append(render_observation_adapter_guidance())
        if domain in (None, "operation"):
            from multigent.verifier_tool.operation.coverage.sampling import render_operation_binding_guidance
            sections.append(render_operation_binding_guidance())
            from multigent.verifier_tool.pool.operation_metadata.protocol import render_io_decoder_guidance
            decoder_guidance = render_io_decoder_guidance(
                context.get('frozen_architecture', {}).get('architecture_contract', {}))
            if decoder_guidance:
                sections.append(decoder_guidance)
            sections.append('''CHECKED-JOB RECORD SHAPE
For functional jobs use the four positional arguments plus literal operations/label:
_contract_record_checked_stimulus("directed",
    {"<exact input data_object>": accepted_logical_inputs},
    {"<exact output data_object>": independent_golden_outputs},
    {"<exact output data_object>": observed_logical_outputs},
    operations=("<exact operation name>",), label="<literal case>")
Do not copy inputs into expected/observed, pass a tolerance argument, or use a
runtime variable for operations/label. The central comparison uses the frozen
maximum_absolute_error_raw_lsb for logical output integers only; shape/count and
captured input/output provenance remain exact. Check status/framing separately.
If a finding targets verification_plan, that field is outside the local source
patch ABI: regenerate the complete structured artifact, never patch an imaginary
verification/verification_plan.json. Keep required tests and policy limits.''')
        assessment_guidance = render_z3_assessment_guidance(context)
        if assessment_guidance:
            sections.append(assessment_guidance)
        if VerifierGenerationOptions.from_context(context).rag_enabled:
            from multigent.verifier_tool.extensions.retrieval.usage import render_support
            sections.append(render_support(context, draft=draft))
        return "\n\n".join(sections)

    @classmethod
    def _build_review_patch_task(
        cls, context: Mapping[str, Any], draft: Mapping[str, Any]
    ) -> str:
        review = cls._patch_review(context)
        if not isinstance(review, Mapping):
            raise AgentRuntimeError("Verifier local patch requires deterministic findings")
        files = []
        for field, owner in (("reference_files", "reference"), ("test_files", "tests")):
            for item in draft[field]:
                filename = cls._safe_python_filename(str(item["path"]), owned_root=owner)
                view = (repair_source_for_prompt(item["content"]) if owner == "tests"
                        else {"content": item["content"]})
                files.append({"path": f"{owner}/{filename}", **view})
        findings, already_addressed, expected_findings = finding_scope(review)
        envelope = {
            "user_request": context["user_request"],
            "verification_policy": context["verification_policy"],
            "frozen_architecture": frozen_contract_for_prompt(context["frozen_architecture"]),
            "extension_worklist": worklist_for_prompt(render_requested_extension_worklist(
                context["frozen_architecture"]["architecture_contract"],
                context["frozen_architecture"]["interface_contract"],
                rag_enabled=VerifierGenerationOptions.from_context(context).rag_enabled,
                retrieval_phase="repair",
            )),
            "review_findings": [
                {"index": index, **dict(finding)}
                for index, finding in enumerate(findings)
                if index in expected_findings
            ],
            "already_applied_finding_indices": sorted(already_addressed),
            "patch_validation_error": review.get("patch_validation_error"),
            "operation_coverage": draft["operation_coverage"],
            "files": files,
        }
        coverage_feedback = context.get("coverage_closure_review")
        from multigent.verifier_tool.prompt_context import artifact_feedback_for_prompt
        feedback = None
        coverage_key = None
        if isinstance(coverage_feedback, Mapping):
            feedback = {
                key: copy.deepcopy(coverage_feedback[key])
                for key in (
                    "missing_bins", "covered_bins", "bin_hits",
                    "missing_bin_definitions", "stimulus_summary", "solver_reachability",
                    "operation_sampling", "instruction",
                )
                if key in coverage_feedback
            }
            feedback = artifact_feedback_for_prompt(feedback)
            if {"runtime_report_missing", "invalid_runtime_report"} & set(
                map(str, feedback.get("missing_bins", []))
            ):
                coverage_key = "coverage_report_failure"
            else:
                coverage_key = "coverage_hit_feedback"
            envelope[coverage_key] = feedback
        if isinstance(review.get("runtime_evidence"), Mapping):
            envelope["runtime_failure_evidence"] = repair_runtime_evidence_for_prompt(
                review["runtime_evidence"], coverage_feedback=feedback, coverage_key=coverage_key,
            )
        targeted_repair_guidance = ""
        if any(finding.get("target_kind") for finding in envelope["review_findings"]):
            targeted_repair_guidance = """For Debugger referrals, use each finding's target_kind,
target and recommended_change to localize the repair. Check the diagnosis against the frozen
contract and cited execution evidence. A source target names the observed version and line.
An operation predicate target names the exact metadata bin. Other hit gaps are context.
Apply related edits only when needed to complete the cited repair.\n"""
        declared_module_names = ", ".join(
            sorted(
                str(item["name"])
                for item in context["frozen_architecture"]["module_manifest"]["modules"]
            )
        ) or "none"
        return f"""Repair the reviewed verifier artifacts with local source patches.

{cls._assertion_prompt_guidance(context, draft=draft)}

{REPAIR_SOURCE_VIEW_GUIDANCE}

{targeted_repair_guidance}
The Verifier-owned portions of the prior oracle/TB are supplied below. Return only the
smallest exact old_text -> new_text source substitutions and, when coverage bins or
point fields change, leaf-level metadata_edits needed for the enumerated findings.
Do not regenerate or return a complete file or coverage catalog. Preserve all
unaffected source, metadata, valid stimulus and checks. Resolve every anchor against
the supplied draft BEFORE any patch in this response is applied; occurrence_line
uses that original draft. Patches in one response must not overlap. Each old_text must occur
exactly once in its named file unless occurrence_line deterministically selects
one of several identical occurrences. Set occurrence_line=null when old_text is
unique. If patch_validation_error lists identical start lines, either widen the
anchor or keep the exact local old_text and set occurrence_line to exactly ONE of
those reported one-based start lines; never guess a different label or insert a
placeholder merely to make an anchor unique. Use a small stable anchor plus new
code to insert a helper. Test functions often share near-identical boilerplate lines (a common
closing assert, a common helper call): before submitting old_text, check whether
that exact snippet could plausibly appear verbatim at more than one call site in
the file (e.g. the same two lines closing two different @cocotb.test functions);
if so, widen old_text with a few more lines of that SAME occurrence's unique
surrounding context or set occurrence_line from the deterministic duplicate-line
error. Only the findings present in
review_findings remain open. Every listed finding index must be referenced by at
least one local edit. Indices in already_applied_finding_indices are historical
and must not appear in any edit.
For a feature_extensions implementation finding, patch only the LLM-owned source
before the ``BEGIN CONTRACT-GENERATED`` marker. Define the exact module-level
assertion/coverage/stimulus symbols there as executable functions and call them
from a reachable cocotb test: use ``def`` for a synchronous checker/classifier and
``async def`` for simulator-driving or cycle-observing work. Assigning a string,
dict, tuple, or other data object to an implementation symbol does not implement
that symbol and will be rejected;
never edit the pipeline-generated monitor/campaign block. To insert missing helpers,
use the exact generated begin marker only as a preserved suffix boundary (or insert
between the preserved annotations end marker and monitor begin marker); the marker
text must remain byte-for-byte unchanged. A temporal extension must
drive real DUT signals, collect simulator-derived evidence across cycles, enforce its
declared bound, and classify the exact declared coverage-bin names. Its reachable test
must classify bins from observed evidence, not merely check a dict/type.
Do not assert a runtime bin hit: an empty hit set can be a stimulus gap.
Use cycle/window parameters to shape an actual loop or driver schedule.
Self-check predicate reachability with legal positive and negative cases, separately
from DUT hit counts. Start any DUT-observing
temporal coverage monitor concurrently before the directed stimulus. For every
DUT-produced output-channel extension, temporal or not, start the code-owned
campaign/driver (or fully drive command and operand inputs) so VALID can actually
occur. A standalone cocotb extension test must start every clock domain it uses,
directly or through a reachable helper, unless the invoked campaign does so. Importing
Clock or only awaiting RisingEdge does not start a clock. Award temporal bins only
from actual trigger evidence; idle/empty traces earn no hit, but missing activation
alone is not a DUT correctness failure. Import a cocotb decorator root before defining its
decorated test. Assigning a parameter to ``_`` is still unused. Merely returning ``invoked``/``sampled``
markers or reading one instantaneous snapshot is not a fix.
If the finding says the entire LLM-owned file is invalid Python and no generated block
was installed, replace that exact invalid file content with a complete valid local
module in one patch. Whole-file replacement remains forbidden for valid Python files.
If coverage_hit_feedback is present, treat its hit counts as the authoritative
result of the previous executed regression. Keep the already covered scenarios;
inspect whether each missing bin has a meaningful predicate and a contract-legal
witness. A reachable unhit bin is a stimulus gap, not an assertion/coverage-quality
failure. Impossible or incorrect predicates need correction; uncertain reachability
remains explicit. Use missing_bin_definitions and stimulus_summary as evidence.
Never claim or synthesize a hit, or assert that all intended bins were hit.
If coverage_report_failure is present, there are no trustworthy hit results:
repair only the report/instrumentation failure named by the findings. Do not
invent bin hits or add stimulus for the report-missing sentinel.
operation_coverage (operation names, coverpoints, bins, predicates, intents,
descriptions) is never literal text inside any source file, in any format,
including as an embedded YAML/JSON-looking block: it is supplied to you and
returned to the runtime purely as structured data. Correct an operation_coverage
definition through metadata_edits. For an executable predicate or sampling binding
in Verifier-owned Python, patch the cited source. Use a patches entry only to change actual
Python source text (stimulus, checkers, helper functions, comments).
One edit may address multiple findings. Use value_json for metadata scalar values,
one appended coverpoint, or one appended bin. Named selectors are stable and never
numeric indices:
/operation_coverage/operation_name=<name>/coverpoints/id=<id>/field to edit a
coverpoint's own field,
/operation_coverage/operation_name=<name>/coverpoints/id=<id>/bins/name=<bin-name>/field
to edit an EXISTING bin's non-identity field (predicate, intent, etc. — this is
the correct path to fix a bin whose meaning/predicate is wrong), or
/operation_coverage/operation_name=<name>/coverpoints/id=<id>/bins/- to append a
brand new bin object, or op "remove" on
/operation_coverage/operation_name=<name>/coverpoints/id=<id>/bins/name=<bin-name>
(no trailing field) to delete one existing bin outright — this is the correct
fix when a finding says a bin represents a value the contract makes impossible
to observe, not a relabel/patch. remove never targets a field beneath the
selector, and refuses to remove a coverpoint's last remaining bin (add its
replacement first, same batch or a prior one). Paths like bins/0/... or
bins/1/... are always rejected; a bin has no stable position, only its name.
A bin's own name/id can never be the edited field via add/replace, even via
the name=<bin-name> selector: to correct what a mislabeled-but-still-reachable
bin means, leave name unchanged and edit its sibling predicate/intent instead
of removing and re-adding it. A bin's predicate is itself an object
{{"op": ..., "args": [...]}}: you can never replace predicate or predicate/args
wholesale in one edit (each is a composite value, always rejected), only their
own scalar leaves — predicate/op (a string) and each existing predicate/args/<i>
(a numeric index into that array, one scalar per edit; args cannot grow or
shrink). predicate/op must be one of exactly these literal strings — no others
are recognized, and there is no boolean/nested-condition combinator: "eq",
"neq", "lt", "lte", "gt", "gte" (each takes exactly 1 arg), "between", "mod_eq",
"mod_ne" (each takes exactly 2 args), "one_of" (1 or more args — this is the op
for "value is one of a set", not "in_set" or "or"), "truthy", "falsy" (each
takes 0 args). A new bin you add via bins/- must use one of these too. Do not
replace operation, point, bin, or entire source-file sections wholesale.
A coverpoint's existing bin names, and an operation's existing coverpoint ids,
are already listed in operation_coverage below: before appending a new one via
bins/- or coverpoints/-, check it is not already present under that exact
name/id. Appending a duplicate name/id is always rejected; if a review finding
says an existing bin's predicate is wrong, that is a 'replace' on its predicate
fields (or a 'remove' of the one bin plus a differently-named 'add', never both
an 'add' of the same name and a later fix attempt on it in the same or a later
round). A review finding's prose (e.g. "includes a negative/minimum bin") is a
paraphrased description of a problem, not a literal name: before writing any
name=<x>/id=<x> selector, find that exact bin/coverpoint in the operation_coverage
listed below and copy its real declared name/id character-for-character — never
infer, guess, or reuse a word from the finding text itself as a selector. If no
bin in the current operation_coverage actually matches what the finding
describes (e.g. it already only has non-negative bins), the finding is likely
already satisfied by a prior edit; do not keep guessing a nonexistent name — use
metadata_edits addressing only what genuinely still needs to change, or a
smaller predicate/intent refinement, referencing this finding's index.

Every bare `assert` you add or leave in a patched region needs a feature comment
immediately above it. Use `# PROTOCOL ASSERTION [exact_feature_id]` for protocol
or lifecycle checks, or `# LLM-GENERATED OPERATION ASSERTION [exact_feature_id]`
for residual operation checks. Preserve the exact feature association; do not
relabel a pipeline-owned duplicate as a different property. A plain description
or `# FEATURE ASSERTION [...]` is not the canonical annotation.

Do not edit either PIPELINE-GENERATED VERIFIER ANNOTATIONS or CONTRACT-GENERATED
PROTOCOL MONITOR blocks with a source patch; code owns them, and the runtime
rebuilds both after your edits apply. STIMULUS_COVERAGE_INTENTS itself is never
a metadata_edits target (metadata_edits only ever targets /operation_coverage/...;
a path starting /stimulus_coverage_intents/... is always rejected) and never a
source patch target either — both are always rejected as edits to a
pipeline-rebuilt declaration. It has its own two structured edits instead. To add
a brand new stimulus label (a MISSING_STIMULUS finding that needs one), use
stimulus_intent_edits with op "add", the new label, and its targets, and
separately add the actual stimulus construction plus a
_contract_record_checked_stimulus(..., label="<same label>") call to the test body
via a normal source patch. The runtime appends your declared label and re-derives
its # STIMULUS comment from that call once both land together. "add" is rejected
if that label is already declared. To make an EXISTING label also cover one or
more additional obligation targets (e.g. a finding says an existing stimulus
should also exercise/validate a target it does not yet list), use
stimulus_intent_edits with op "add_targets", that same existing label, and only
the new target(s) to add — it merges them into the label's existing targets list
and is rejected if the label is not already declared or if every listed target
is already present. Neither op can remove a label or a target, or rename one.
Do not weaken existing assertions or
coverage. Change stimulus only when a MISSING_STIMULUS or
INVALID_STIMULUS_MAPPING finding requires it. A response/output limit, patch-format
problem, Python problem, or coverage implementation choice is a Verifier defect,
never an architecture conflict. Return ARCHITECTURE_CONFLICT only for a genuine
unresolved contradiction in externally observable frozen semantics. If you do,
architecture_conflict.affected_modules must contain only exact names from
module_manifest.modules[].name. The declared modules for this contract are:
{declared_module_names}. Never put a test or reference file name/path there.

Verification-scope flags are domain-local. In particular,
``operation_stimulus_ledger_required=false`` and
``operation_coverage_required=false`` disable only the operation-domain ledger and
operation coverage for a contract with no operation. They do not disable protocol or
lifecycle extension execution. Implement those extensions in an ordinary reachable
Verifier-owned cocotb test, using the frozen DUT signals directly for residual logic.
Pipeline-managed components remain automatically installed/invoked and must not be
called manually, but their presence never requires an additional Architect callback
or test-attachment contract.

After applying your patches, the runtime reparses and validates the complete source,
then sends it through the independent review again before simulation.

FROZEN INPUT, FINDINGS, AND EXISTING SOURCES
""" + yaml.safe_dump(envelope, sort_keys=False, default_flow_style=False)

    @staticmethod
    def _with_contract_generated_blocks(
        result: Mapping[str, Any], context: Mapping[str, Any]
    ) -> dict[str, Any]:
        prepared = copy.deepcopy(dict(result))
        prepared.setdefault("feature_extensions", [])
        if prepared.get("status") != "VERIFICATION_READY":
            return prepared
        interface_plan = build_interface_coverage_plan(
            context["frozen_architecture"]["interface_contract"]
        )
        known_annotation_domains = {str(item["id"]): "protocol"
                                    for item in interface_plan.get("obligations", [])}
        for request in context["frozen_architecture"]["architecture_contract"].get("verification_extensions", []):
            for identity in (str(request["id"]), "extension." + str(request["id"])):
                known_annotation_domains[identity] = str(request["domain"])
        from multigent.verifier_tool.extensions.assertion_annotations import annotate_bound_assertions
        from multigent.verifier_tool.orchestration.failure_reporting import same_test_source
        requests = {str(r["id"]): r for r in context["frozen_architecture"]["architecture_contract"].get("verification_extensions", [])}
        for item in prepared.get("test_files", []):
            item["content"] = canonicalize_assertion_comment_aliases(item["content"], known_annotation_domains)
            bindings = {}
            parameters = set()
            for bundle in prepared.get("feature_extensions", []):
                if not isinstance(bundle, Mapping):
                    continue
                request = requests.get(str(bundle.get("request_id", "")))
                if request is None:
                    continue
                parameters.update(request.get("parameters", {}))
                for branch in ("assertion", "coverage", "stimulus"):
                    branch_spec = bundle.get(branch, {})
                    if isinstance(branch_spec, Mapping) and isinstance(branch_spec.get("parameters", {}), Mapping):
                        parameters.update(branch_spec.get("parameters", {}))
                assertion_spec = bundle.get("assertion", {})
                implementation = assertion_spec.get("implementation", {}) if isinstance(assertion_spec, Mapping) else {}
                if not isinstance(implementation, Mapping):
                    continue
                if (implementation.get("kind") == "verifier_python"
                        and same_test_source(str(implementation.get("file", "")), str(item["path"]))):
                    bindings.setdefault(str(implementation.get("symbol", "")), set()).add((str(request["domain"]), str(request["id"])))
            item["content"] = annotate_bound_assertions(
                item["content"], assertions={name: next(iter(values)) for name, values in bindings.items() if len(values) == 1},
                configuration_parameters=frozenset(parameters),
            )
        operation_metadata = build_architect_operation_metadata(
            context["frozen_architecture"]["architecture_contract"],
            context["frozen_architecture"]["interface_contract"],
        )
        formula_coverage_concepts = solver_compiled_formula_concepts(
            operation_metadata
        )
        supported = supported_code_owned_concepts(operation_metadata)
        for operation_name, concepts in formula_coverage_concepts.items():
            supported.setdefault(operation_name, set()).update(concepts)
        campaign_support = automatic_campaign_support(
            operation_metadata,
            context["frozen_architecture"]["architecture_contract"],
        )
        automatic_campaign_supported = bool(campaign_support["supported"])
        # Embedding the executable campaign test is safe to relax to "at
        # least one operation qualifies": the campaign's own per-operation
        # loop (orchestration/campaign.py) skips any operation that
        # individually fails automatic_campaign_support's checks, so a
        # contract with a mix of known and unknown protocols/lifecycles still
        # gets automatic driving for the operations that do qualify.
        any_operation_campaign_supported = bool(campaign_support["any_operation_supported"])
        # synthesize_code_owned_operation_coverage is per-concept, not
        # per-operation or all-or-nothing: it generates deterministic
        # coverpoints only for concepts supported_code_owned_concepts marks
        # code-owned and preserves the LLM's own supplied points for every
        # other concept untouched (see its own per-concept "code_owned"/
        # "preserved" split) -- so it is safe, and correct, to call
        # unconditionally rather than gate it on every operation qualifying.
        try:
            prepared["operation_coverage"] = (
                synthesize_code_owned_operation_coverage(
                    list(prepared.get("operation_coverage", [])),
                    context["frozen_architecture"]["architecture_contract"],
                    operation_metadata,
                )
            )
        except ValueError as exc:
            raise AgentRuntimeError(
                f"Cannot synthesize code-owned operation coverage: {exc}"
            ) from exc
        operation_points = [
            (
                str(spec.get("operation_name", "")),
                str(point.get("id", "")),
                str(point.get("concept", "")),
            )
            for spec in prepared.get("operation_coverage", [])
            for point in spec.get("coverpoints", [])
        ]
        # Use the canonical helper directly because local point IDs may already
        # contain the operation prefix after a prior model revision.
        code_owned_ids = {
            canonical_operation_obligation_id(operation_name, point.get("id"))
            for spec in prepared.get("operation_coverage", [])
            for operation_name in [str(spec.get("operation_name", ""))]
            for point in spec.get("coverpoints", [])
            if str(point.get("concept", ""))
            in supported.get(operation_name, set())
        }
        all_points_code_owned = bool(operation_points) and len(code_owned_ids) == len(operation_points)
        try:
            minimum_randomized = int(
                context.get("verification_policy", {}).get(
                    "randomized_transactions_minimum", 0
                )
            )
            for index, item in enumerate(prepared["test_files"]):
                from multigent.verifier_tool.orchestration.failure_reporting import execution_role_bindings
                file_plan = {**interface_plan, "execution_roles": execution_role_bindings(
                    prepared.get("feature_extensions", []), str(item["path"]))}
                item["content"] = normalize_operation_sampling_bindings(
                    str(item["content"]),
                    code_owned_ids=code_owned_ids,
                    all_points_code_owned=all_points_code_owned,
                )
                if "STIMULUS_COVERAGE_INTENTS" in str(item["content"]):
                    item["content"] = install_pipeline_generated_annotations(
                        str(item["content"])
                    )
                item["content"] = install_contract_generated_block(
                    str(item["content"]),
                    file_plan,
                    context["frozen_architecture"]["architecture_contract"],
                    include_automatic_campaign=(
                        any_operation_campaign_supported and index == 0
                    ),
                    randomized_transactions_minimum=minimum_randomized,
                )
        except (SyntaxError, ValueError) as exc:
            raise AgentRuntimeError(
                f"Cannot install contract-generated TB monitor: {exc}"
            ) from exc
        return prepared

    @staticmethod
    def _prompt_interface_coverage_plan(
        plan: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Keep all obligations while omitting repeated runtime-only bindings.

        The executable plan repeats resolved channel/group bindings inside every
        obligation because the runtime consumes obligations independently. The
        frozen interface contract is already in the model prompt, so authoring
        needs exact IDs, scopes, descriptions, and bins rather than dozens of
        copies of the same AXI channel map. Persistence and simulation continue
        to use the original full plan.
        """

        kept_fields = (
            "id",
            "template",
            "scope",
            "scope_name",
            "description",
            "sample_unit",
            "controllability",
            "bins",
        )
        return {
            "schema_version": plan.get("schema_version"),
            "source": plan.get("source"),
            "representation": "authoring_view_full_obligations_runtime_bindings_omitted",
            "coverage_obligation_ids_to_declare": [
                str(obligation["id"])
                for obligation in plan.get("obligations", [])
                if isinstance(obligation, Mapping) and obligation.get("id")
            ],
            "obligation_ids_with_required_bins": [
                str(obligation["id"])
                for obligation in plan.get("obligations", [])
                if isinstance(obligation, Mapping)
                and obligation.get("id")
                and any(
                    isinstance(bin_spec, Mapping) and bin_spec.get("required") is True
                    for bin_spec in obligation.get("bins", [])
                )
            ],
            "binding_authority": {
                "source": "frozen_architecture.interface_contract.channels_and_signals",
                "hidden_runtime_binding_map_required": False,
                "rule": (
                    "Bind Verifier-authored code directly to exact declared DUT signal "
                    "names. Call only component_resolution.required_reuse_component_ids "
                    "using their call_contract; an empty list requires no helper map."
                ),
            },
            "obligations": [
                {
                    key: copy.deepcopy(obligation[key])
                    for key in kept_fields
                    if key in obligation
                }
                for obligation in plan.get("obligations", [])
                if isinstance(obligation, Mapping)
            ],
        }

    @staticmethod
    def _source_repair_draft(context: Mapping[str, Any]) -> dict[str, Any] | None:
        # Any semantic-validation failure with a valid, still-VERIFICATION_READY
        # previous draft goes through this targeted correction (previous content
        # shown, told the exact validator_error, told to change only what is
        # implicated) instead of the full from-scratch _build_task prompt, which
        # has no memory of the previous attempt or what specifically broke it.
        review = context.get("semantic_validation_review")
        if not isinstance(review, Mapping):
            return None
        if VerifierAgent._requires_full_artifact_repair(review):
            return None
        draft = review.get("previous_verifier_output")
        if not isinstance(draft, Mapping) or draft.get("status") != "VERIFICATION_READY":
            return None
        if not draft.get("reference_files") or not draft.get("test_files"):
            return None
        if validate_operation_coverage(
            context["frozen_architecture"]["architecture_contract"],
            draft.get("operation_coverage", []),
        ) or validate_frozen_operation_scope(
            context["frozen_architecture"]["architecture_contract"],
            draft.get("operation_coverage", []),
        ):
            return None  # Invalid metadata still needs the normal full correction.
        # Operation metadata and the frozen scope were checked above.  Any
        # remaining obligation mismatch is therefore confined to the test-file
        # metadata/source pair and is safe for the local source-repair path.
        return copy.deepcopy(dict(draft))

    @classmethod
    def _merge_source_repair(
        cls, draft: Mapping[str, Any], sources: Mapping[str, Any],
    ) -> dict[str, Any]:
        result = copy.deepcopy(dict(draft))
        result["status"] = sources["status"]
        result["architecture_conflict"] = sources["architecture_conflict"]
        result["known_verification_gaps"] = list(sources["known_verification_gaps"])
        # This is a source-patch response, not a fresh Verifier result. A strict
        # API cannot omit a required field; null (and legacy []) denotes no
        # metadata update. Dropping a frozen request is never a legal edit, and
        # all preserved bundles still undergo full source/runtime validation.
        if sources.get("feature_extensions"):
            result["feature_extensions"] = copy.deepcopy(
                list(sources["feature_extensions"])
            )
        if sources["status"] == "ARCHITECTURE_CONFLICT":
            if sources["files"]:
                raise AgentRuntimeError("ARCHITECTURE_CONFLICT must not emit source files")
            result["reference_files"] = []
            result["test_files"] = []
            result["feature_extensions"] = []
            return result
        expected = {}
        for field, owner in (("reference_files", "reference"), ("test_files", "tests")):
            for item in result[field]:
                filename = cls._safe_python_filename(item["path"], owned_root=owner)
                expected[f"{owner}/{filename}"] = item
        emitted = {}
        for item in sources["files"]:
            path = item["path"]
            if path in emitted:
                raise AgentRuntimeError(f"Source completion duplicates file: {path}")
            emitted[path] = item["content"]
        unknown = sorted(emitted.keys() - expected.keys())
        if unknown:
            raise AgentRuntimeError(
                f"Source completion contains unknown planned files: {unknown}"
            )
        if not emitted:
            raise AgentRuntimeError(
                "Source completion must replace at least one planned file"
            )
        for path, item in expected.items():
            if path in emitted:
                item["content"] = emitted[path]
        try:
            result = synchronize_test_coverage_metadata(result)
        except (SyntaxError, ValueError) as exc:
            raise AgentRuntimeError(str(exc)) from exc
        result["summary"] = "Verifier source completion; deterministic validation and simulation remain authoritative."
        return result

    @classmethod
    def _build_source_repair_task(cls, context: Mapping[str, Any], draft: Mapping[str, Any]) -> str:
        envelope = {key: context[key] for key in (
            "user_request", "verification_policy", "frozen_architecture",
            "execution_configuration", "provenance",
        ) if key in context}
        envelope = verification_context_for_prompt(envelope)
        envelope["verification_plan"] = draft["verification_plan"]
        envelope["operation_coverage"] = draft["operation_coverage"]
        envelope["feature_extensions"] = draft.get("feature_extensions", [])
        # Source repair must retain the same exact reusable-component authority
        # as first generation.  Without this worklist the model sees helper IDs
        # in the old bundle but loses their inspected signatures, runtime
        # bindings, execution ownership, and residual boundary on every retry.
        rendered_extension_worklist = worklist_for_prompt(render_requested_extension_worklist(
            context["frozen_architecture"]["architecture_contract"],
            context["frozen_architecture"]["interface_contract"],
            rag_enabled=VerifierGenerationOptions.from_context(context).rag_enabled,
            retrieval_phase="repair",
        ))
        try:
            envelope["extension_worklist"] = yaml.safe_load(
                rendered_extension_worklist
            )
        except yaml.YAMLError:
            # The no-extension form is intentionally one human-readable line,
            # not a YAML document. Preserve it verbatim rather than turning an
            # otherwise repairable ordinary design into a prompt-build error.
            envelope["extension_worklist"] = rendered_extension_worklist
        try:
            envelope["operation_sampling_bindings"] = extract_operation_sampling_bindings(
                [item["content"] for item in draft["test_files"]]
            )
        except OperationSamplingError:
            # previous_content itself may be exactly what is broken (e.g. the
            # rejected prior draft that made this repair round happen in the
            # first place). This field is supplementary context only; a raw
            # extraction failure here must never crash task construction, since
            # validator_error below already tells the model the real defect and
            # previous_content still lets it see and fix the actual bindings.
            envelope["operation_sampling_bindings"] = []
        envelope["interface_coverage_plan"] = cls._prompt_interface_coverage_plan(
            build_interface_coverage_plan(
                context["frozen_architecture"]["interface_contract"]
            )
        )
        review = context.get("semantic_validation_review")
        envelope["validator_error"] = (
            review.get("validator_error") if isinstance(review, Mapping) else None
        )
        if isinstance(review, Mapping) and review.get("response_delivery_error"):
            envelope["response_delivery_error"] = review["response_delivery_error"]
        # A source+bundle correction uses a different schema from a local
        # source patch, but must not lose the same actionable review findings.
        envelope["repair_findings"] = (
            copy.deepcopy(review.get("findings", [])) if isinstance(review, Mapping) else []
        )
        if isinstance(review, Mapping) and isinstance(review.get("runtime_evidence"), Mapping):
            envelope["runtime_failure_evidence"] = repair_runtime_evidence_for_prompt(review["runtime_evidence"])
        envelope["planned_files"] = []
        for field, owner in (("reference_files", "reference"), ("test_files", "tests")):
            for item in draft[field]:
                view = (repair_source_for_prompt(item["content"], preserve_line_numbers=False) if owner == "tests"
                        else {"content": item["content"]})
                envelope["planned_files"].append({
                    **{key: value for key, value in item.items() if key != "content"},
                    "path": f"{owner}/{cls._safe_python_filename(item['path'], owned_root=owner)}",
                    "previous_content": view["content"],
                    **{key: value for key, value in view.items() if key != "content"}})
        declared_module_names = ", ".join(
            sorted(
                str(item["name"])
                for item in context["frozen_architecture"]["module_manifest"]["modules"]
            )
        ) or "none"
        return cls._assertion_prompt_guidance(context, draft=draft) + "\n\n" + SOURCE_COMPLETION_VIEW_GUIDANCE + "\n\n" + """Complete the missing executable sources in one counted Verifier correction.

validator_error names the exact defect that made previous_content invalid. Preserve
unaffected behavior and file paths, but you may rewrite the Verifier-owned portion of
one file when the listed defects are cross-cutting (for example, a monitor must begin
before stimulus and feed both assertion and coverage). The schema still requires the
complete resulting content of every file you choose to return; unchanged planned files
may be omitted as described below. Never treat your own previous source, its generated
marker placement, or a requested source correction as an ARCHITECTURE_CONFLICT.

If response_delivery_error is present, the previous response was incomplete.
Still fix validator_error. Return only changed files and keep incidental text short.

Exception: if a specific file's previous_content is itself genuinely incomplete or
truncated independent of validator_error — it ends mid-statement, or ends cleanly
but is missing an actual required test body (e.g. only helper/observer functions
are defined, with no real @cocotb.test implementation) — local preservation
of that one file is impossible by construction. In that case only, write a fresh
complete replacement for that file (reusing its still-valid helpers, stimulus, and
structure where you can) while preserving every OTHER file's behavior except for
validator_error's own fix. This is a normal, expected
correction here, never a reason to return ARCHITECTURE_CONFLICT: Architect has no
artifact that repairs the Verifier's own prior incomplete generation.

If validator_error says a stimulus needs a "# STIMULUS [label]" comment, do not
just insert that comment line: the runtime strips every such comment and
regenerates it only next to a `_contract_record_checked_stimulus(..., label="...")`
call whose label is a literal string constant at that exact call site. A shared
helper that receives label as a parameter and forwards it with `label=label` can
never get its comment restored, no matter how many times you add it. Fix this by
passing the literal label string directly at each `_contract_record_checked_stimulus`
call site (inline the call at each case, or add a small per-case wrapper that
passes the literal), not by editing comments.

If validator_error says the Verifier must not duplicate a pipeline-owned catalog
assertion, the fix is to delete that redundant `assert` statement entirely (and
its now-orphaned comment above it), not to relabel, strip, or reword the comment.
Catalog operation assertions (the required_properties/feature_checks already
defined for this operation's family, e.g. accumulation or post_processing) are
generated and checked by the pipeline itself; the Verifier must never author its
own assert for a concept the catalog already owns. Only taxonomy-missing features
(behavior with no catalog entry) may carry a Verifier-authored
`# LLM-GENERATED OPERATION ASSERTION [feature]` assert. Removing just the comment
while leaving the assert in place, or renaming its label, does not resolve this
error and produces the opposite "assert needs a feature comment" error instead —
the assert itself must go.

Return status, files (path and complete content), architecture_conflict,
known_verification_gaps, and feature_extensions. Use feature_extensions=null when
the source correction does not require bundle changes: strict transport requires
the field, so it cannot be omitted. Legacy [] also means no bundle updates in this
source-only patch, never deletion of required frozen requests. A fresh complete
generation must still return all required bundles. If bundle metadata needs changes,
return the complete resulting NONEMPTY bundle set, including unaffected bundles.
When feature_extensions is implicated, mechanically rebuild the affected bundle and
source together: bindings must contain every required-observation name from the frozen
request; assertion, coverage, and stimulus must use three distinct module-level
functions; declare in each branch only parameters that its own function consumes; call
every scenario with its exact values; and have one reachable cocotb test start a
free-running Clock for every independently driven clock signal used by that test
(directly or through a reachable helper), then start the observer before stimulus,
assert the checker result and record only coverage bins supported by evidence.
Do not assert a runtime bin hit. Importing Clock or only awaiting RisingEdge does not start a clock. Do not copy all Architect request parameters into
all three branch parameter maps merely because they exist in the request.
Independent expectation/configuration arguments such as expected_payloads must be
declared in that branch's parameters (with an independent reference default). Otherwise
an undeclared argument is treated as required observed evidence and must be DUT-derived.
Do not relabel cycle_trace/transaction_trace or another required observation as a parameter.
When a normative helper returns a passed field, directly assert result['passed'] with
the required feature comment at that call site; merely storing/ignoring it is invalid.
Accepted feature-comment syntax is exactly '# PROTOCOL ASSERTION [exact_feature_id]'
for protocol/lifecycle checks or '# LLM-GENERATED OPERATION ASSERTION [exact_feature_id]'
for residual operation checks. '# FEATURE ASSERTION [...]' is NOT an accepted spelling.
Temporal stimulus must declare and consume a real schedule knob, such as wait_cycles,
in a loop, ClockCycles wait, or reusable driver call. Unexecuted scenarios are
stimulus gaps to report separately. A fixed delay plus only address parameters is not a parameterized
schedule. Fix the branch metadata and source together when this diagnostic appears.
Do not pass [] for a required observation. From capture_public_port_trace, cycle_trace
is a flat exact-port dictionary list; the residual can derive accepted transaction
records from those actual samples. For independent clocks use the required plural
capture_protocol_event_traces and each binding's nested cycle/transaction records:
sample['signals'][exact_port], not sample.get(exact_port, 0). Missing fields must fail.
For forwarding contracts an independently preselected responder payload/error is a
valid reference: compare the source response against that expectation AND the matching
observed destination completion. Never compare a port value to itself, treat activity
as payload correctness, or credit an unobserved required reset/transaction bin.
An assertion wrapper must itself make an observable decision: a reliable pattern is
``ok, errors = checker(trace); assert ok, '; '.join(errors); return True`` and the
reachable cocotb test must call ``assert wrapper(observed_trace) is True``. Returning
a dict such as ``{{"passed": ok}}`` is not an assertion. Do not instead point the
bundle at a lower-level checker whose return value the reachable test ignores. For
coverage, record only bins whose predicates match actual evidence. Missing hits
are reported for stimulus improvement, not asserted as correctness failures.
Use ``extension_worklist[].component_resolution`` as the exact reuse authority during
repair, just as in first generation. Call every required reusable component through its
listed ``call_contract`` and ``runtime_bindings``. If validator_error says the named
stimulus function only waits, that stimulus function itself must drive a DUT input or
await the selected reusable driver; calling the driver only from its parent test while
leaving the declared stimulus function passive is not a fix.
Preserve every unaffected ``STIMULUS_COVERAGE_INTENTS`` declaration exactly. It must
remain one non-empty literal list of ``{"label": <string>, "targets": [<string>, ...]}``
entries. Never omit it, convert it to a mapping keyed by label, or replace it with an
empty list while repairing an unrelated extension checker, classifier, or stimulus.
Metadata is reused by the runtime; coverage plans, catalogs, and ordinary test
metadata must not be regenerated. Return each changed planned file in full. Omit an
unchanged planned file and the runtime preserves its previous content. Return at least
one changed file, and never return an unknown path. JSON content strings are executed
verbatim; there is no later delivery step.
Imports/declarations/comments alone are invalid: emit actual async test functions.
Choose your oracle, helpers and stimulus code independently from the frozen
semantics. No RTL/source-derived evidence is present. Do not weaken any checks.
The regression uses declared parameter defaults without overrides. Verifier owns
custom observer implementations and scheduling; exact unpromised cycle timing and missing
prior TB are not architecture conflicts. Genuine unresolved external contradictions
may still return ARCHITECTURE_CONFLICT with exact evidence and no files.
""" + f"""If you do, architecture_conflict.affected_modules must contain only exact
names from module_manifest.modules[].name. The declared modules for this contract
are: {declared_module_names}. Never put a test or reference file name/path there.
""" + """
Use cocotb 2.x and one free-running Clock task per independently driven clock domain
used by each test. Use finite literal timeout_time
and timeout_unit in every @cocotb.test decorator, with @contract_coverage() directly
below it (import from multigent.verifier_tool). Drive on the inactive clock edge,
Never call ``_contract_generated_monitor`` yourself: ``@contract_coverage()`` starts
exactly one monitor and resets/finalizes per-test runtime state.
settle/sample ready/valid/payload before the active edge, then commit that recorded
handshake. Never infer transfer from post-edge signals. Hold presented valid/payload
until transfer; optional idle delays before presentation are legal. Use independent
producers for channels that can interleave, and one owner per driven signal. Keep
ReadOnly observers separate from active drivers. Observe/check completion and error
each cycle concurrently with traffic, not only after producer tasks finish.

Implement the requested reference math and serialization with independent analytical
sanity checks. Generate directed boundaries plus the policy's seeded randomized
transaction minimum. Count outputs on handshakes, compare all against the reference,
check framing/reset/illegal-command behavior, and drive real protocol scenarios for
the supplied interface obligations. Declare each file's coverage_obligations exactly
in its module-level literal COVERAGE_OBLIGATIONS. Copy IDs byte-for-byte.

After each complete DUT job, call the code-inserted
_contract_record_checked_stimulus(kind, actual_inputs, expected_outputs,
observed_outputs, operations=(exact_operation_name, ...), label=...) with full,
equally structured JSON-serializable expected and observed outputs. It applies the
taxonomy-owned assertions for catalog features and records the stimulus only after
they pass. The inserted helper also links every listed operation to that checked
stimulus; do not import or call sample_operation or raw record_stimulus yourself.
Every selected bin must be deliberately exercised by
real submitted and checked traffic. Never fabricate hits or sample synthetic jobs.
Use no filesystem, subprocess, network or dynamic import capabilities. Keep prose
minimal; spend output on working source bodies and include useful failure context.
Do not emit names beginning _contract_generated_, _contract_record_, or CONTRACT_.
Code adds the frozen protocol assertions, catalog-operation assertion wrapper, and
single-snapshot monitor as a visibly marked final block after your response.
Declare one statically resolvable
STIMULUS_COVERAGE_INTENTS list of {"label": "case_id", "targets":
["exact.obligation.id", ...]} entries. Across all test files the targets must cover
every supplied interface and operation obligation. Code normalizes this metadata
into a literal and adds the stimulus section and ``# STIMULUS [case_id]`` comments;
do not spend output writing those comments. Use the same literal case_id as each
_contract_record_checked_stimulus label.
The exact ``# === LLM-GENERATED OPERATION ASSERTIONS ===`` section is only for
features absent from the selected taxonomy family. Put
``# LLM-GENERATED OPERATION ASSERTION [feature]`` immediately above each such
custom assert and include useful input/expected/observed/signal context in its
failure message. Do not reimplement catalog-feature assertions. Review will compare
actual stimulus code with these claims.
Preserve supplied operation_sampling_bindings only for unknown/novel points as a
literal module-level OPERATION_SAMPLING_BINDINGS list. Known points listed in
architect_operation_metadata are assembled and classified by verifier_tool and
must not get an LLM binding. The remaining bindings are static DUT connections,
not coverage values: the trusted observer samples their points. Every remaining
point needs a reusable binding or custom observer(values, state). Preserve
or implement its local synchronous function and helpers in the test module. Runtime
reads the fields and invokes it; None means no observation, a scalar is evaluated
by the normal coverage predicates. Never try to hit coverage from driver values.
The generated wrapper's internal sample_operation only links the checked job; it
is not a Verifier-authored sampling API call.

FROZEN INPUT AND REUSED GENERATION PLAN
""" + yaml.safe_dump(envelope, sort_keys=False, default_flow_style=False)

    def persist_validated_result(
        self,
        *,
        result: Mapping[str, Any],
        context: Mapping[str, Any],
        root: Path,
    ) -> dict[str, Any]:
        """Validate and persist an already generated structured verifier result."""

        # Check the explicit answer format before generated-monitor assembly can
        # obscure a missing assessment with unrelated downstream diagnostics.
        self.last_generated_result = copy.deepcopy(dict(result))
        assessment_report = self._z3_assessment_report(result, context)
        self._validate_tool_imports(result)
        result = self._with_contract_generated_blocks(result, context)
        try:
            result = synchronize_test_coverage_metadata(result)
        except (SyntaxError, ValueError) as exc:
            raise AgentRuntimeError(str(exc)) from exc
        # If validation exposes a different defect, local-repair callers must
        # continue from this normalized candidate, not stale duplicate metadata.
        self.last_generated_result = copy.deepcopy(result)
        self._validate_context(context)
        review_notes: list[str] = []
        self._validate_prepared_result(result=result, context=context, review_notes=review_notes)
        reference_dir = root / "reference"
        tests_dir = root / "tests"
        verification_dir = root / "verification"
        for directory in (reference_dir, tests_dir, verification_dir):
            directory.mkdir(parents=True, exist_ok=True)
        if result["status"] == "VERIFICATION_READY":
            for directory in (reference_dir, tests_dir):
                for stale in directory.glob("*.py"):
                    stale.unlink()
            for item in result["reference_files"]:
                self._write_python(reference_dir, item, owned_root="reference")
            for item in result["test_files"]:
                self._write_python(tests_dir, item, owned_root="tests")
            (verification_dir / "verification_plan.yaml").write_text(
                yaml.safe_dump(result["verification_plan"], sort_keys=False, default_flow_style=False),
                encoding="utf-8",
            )
            coverage_plan = build_interface_coverage_plan(
                context["frozen_architecture"]["interface_contract"]
            )
            (verification_dir / "interface_coverage_plan.yaml").write_text(
                yaml.safe_dump(coverage_plan, sort_keys=False, default_flow_style=False),
                encoding="utf-8",
            )
            operation_plan = operation_plan_for_tests(
                result["operation_coverage"], [item["content"] for item in result["test_files"]],
                context["frozen_architecture"]["architecture_contract"],
                context["frozen_architecture"]["interface_contract"],
            )
            (verification_dir / "operation_sampling_bindings.yaml").write_text(
                yaml.safe_dump(extract_operation_sampling_bindings([item["content"] for item in result["test_files"]]), sort_keys=False),
                encoding="utf-8",
            )
            (verification_dir / "operation_coverage_plan.yaml").write_text(
                yaml.safe_dump(operation_plan, sort_keys=False, default_flow_style=False),
                encoding="utf-8",
            )
            (verification_dir / "feature_extensions.yaml").write_text(
                yaml.safe_dump(
                    result.get("feature_extensions", []),
                    sort_keys=False,
                    default_flow_style=False,
                ),
                encoding="utf-8",
            )
            extension_manifest = build_feature_extension_manifest(
                context["frozen_architecture"]["architecture_contract"],
                result.get("feature_extensions", []),
                source_files=[*result["reference_files"], *result["test_files"]],
                interface=context["frozen_architecture"]["interface_contract"],
            )
            (verification_dir / "feature_extension_manifest.yaml").write_text(
                yaml.safe_dump(
                    extension_manifest,
                    sort_keys=False,
                    default_flow_style=False,
                ),
                encoding="utf-8",
            )
            combined_plan = merge_coverage_plans(
                coverage_plan, operation_plan, build_extension_coverage_plan(extension_manifest))
            combined_plan["requirements"] = {
                key: context["verification_policy"].get(key, default)
                for key, default in (("randomized_transactions_minimum", 0),
                                     ("randomized_stimulus_enabled", True))}
            (verification_dir / "combined_coverage_plan.yaml").write_text(
                yaml.safe_dump(
                    combined_plan,
                    sort_keys=False,
                    default_flow_style=False,
                ),
                encoding="utf-8",
            )
            (verification_dir / "verifier_result.json").write_text(
                json.dumps(result, indent=2) + "\n", encoding="utf-8"
            )
            (verification_dir / "static_review_advisories.json").write_text(
                json.dumps({'blocking': False, 'notes': list(dict.fromkeys(review_notes)),
                    'semantic_quality': 'REQUIRES_REVIEW', 'coverage_closure_required': False}, indent=2) + '\n',
                encoding='utf-8')
            (verification_dir / "z3_assessment.json").write_text(
                json.dumps(assessment_report, indent=2) + "\n", encoding="utf-8"
            )
        return result

    def run_from_state(self, state: Mapping[str, Any]) -> dict[str, Any]:
        context = state.get("verification_context")
        if not isinstance(context, Mapping) or not context:
            user_request = state.get("user_request")
            if not isinstance(user_request, str) or not user_request.strip():
                raise AgentRuntimeError("Verifier node requires verification_context or user_request")
            context = build_verification_context(
                user_request=user_request,
                architecture_dir=Path(state.get("architecture_dir", WORKSPACE_ROOT / "architecture")),
            )

        run_id = str(state.get("run_id", "langgraph"))
        architecture_version = int(state.get("architecture_version", 0))
        architecture_revision = int(state.get("architecture_revision", 0))
        repair_iteration = int(state.get("repair_iteration", 0))
        verifier_revision = int(state.get("verifier_revision", 0))
        result = self.run(
            context,
            run_id=(
                f"{run_id}-verify-av{architecture_version}-ar{architecture_revision}"
                f"-r{repair_iteration}-v{verifier_revision}"
            ),
        )
        return {
            "verifier_status": result["status"],
            "verifier_result": result,
            "verification_plan": result["verification_plan"],
            "architecture_conflict": result["architecture_conflict"],
            "verification_context": dict(context),
        }

    @classmethod
    def _write_python(cls, target: Path, item: Mapping[str, Any], *, owned_root: str) -> None:
        filename = cls._safe_python_filename(str(item["path"]), owned_root=owned_root)
        content = str(item["content"])
        (target / filename).write_text(content if content.endswith("\n") else content + "\n", encoding="utf-8")

    @classmethod
    def _validate_result(cls, *, result: Mapping[str, Any], context: Mapping[str, Any]) -> None:
        cls._validate_prepared_result(
            result=cls._with_contract_generated_blocks(result, context),
            context=context,
        )

    @staticmethod
    def _build_task(context: Mapping[str, Any]) -> str:
        serialized = yaml.safe_dump(verification_context_for_prompt(context), sort_keys=False, default_flow_style=False)
        signal_roles = render_signal_role_catalog()
        interface_semantics = render_interface_semantic_catalog()
        coverage_seed = yaml.safe_dump(
            derive_interface_coverage_seed(
                context["frozen_architecture"]["interface_contract"]
            ),
            sort_keys=False,
            default_flow_style=False,
        )
        coverage_plan = yaml.safe_dump(
            VerifierAgent._prompt_interface_coverage_plan(
                build_interface_coverage_plan(
                    context["frozen_architecture"]["interface_contract"]
                )
            ),
            sort_keys=False,
            default_flow_style=False,
        )
        operation_catalog = (
            render_operation_coverage_catalog()
            + "\n"
            + render_operation_assertion_catalog()
        )
        sampling_catalog = render_operation_sampling_catalog()
        architecture = context["frozen_architecture"]["architecture_contract"]
        scope = architecture.get("verification_scope", {})
        if (not architecture.get("operations")
                and scope.get("operation_coverage_required") is False
                and scope.get("operation_stimulus_ledger_required") is False):
            # Normative operation APIs are irrelevant only when the frozen
            # contract explicitly excludes that domain. Keep interface and
            # residual component call contracts intact in both RAG arms.
            operation_catalog = "Not applicable: frozen scope declares no operations."
            sampling_catalog = "Not applicable: operation sampling is explicitly disabled."
        operation_metadata = build_architect_operation_metadata(
            context["frozen_architecture"]["architecture_contract"],
            context["frozen_architecture"]["interface_contract"],
        )
        formula_coverage_concepts = solver_compiled_formula_concepts(
            operation_metadata
        )
        unrepresentable_operations = list(operation_metadata.get("unrepresentable_operations", []))
        campaign_support = automatic_campaign_support(
            operation_metadata,
            context["frozen_architecture"]["architecture_contract"],
        )
        # synthesize_code_owned_operation_coverage is per-concept, not
        # per-operation: called with no prior LLM specs, it emits
        # deterministic coverpoints for exactly the concepts
        # supported_code_owned_concepts already says are code-owned (which
        # is an arithmetic/classifier question, independent of whether this
        # operation's protocol or lifecycle also qualifies) and silently
        # omits everything else -- safe to compute unconditionally, in the
        # fully-supported case and the partial one alike, since a concept it
        # cannot yet own just does not appear in the seed.
        code_owned_coverage_seed = yaml.safe_dump(
            synthesize_code_owned_operation_coverage(
                [],
                context["frozen_architecture"]["architecture_contract"],
                operation_metadata,
            ),
            sort_keys=False,
            default_flow_style=False,
        )
        from multigent.verifier_tool.extensions.authoring import extension_requests
        residual_requests = extension_requests(
            context["frozen_architecture"]["architecture_contract"]
        )
        if campaign_support["supported"] and residual_requests:
            automatic_ownership_text = f"""
CODE-OWNED BASE CAMPAIGN WITH EXPLICIT LLM-OWNED RESIDUALS
--------------------------------------------------------
- The known operation/interface/lifecycle subset has an executable code-owned
  campaign. This does NOT mean the whole contract is supported: every request
  in EXACT CONTRACT-LOCAL EXTENSION WORKLIST remains LLM-owned and mandatory.
- Code installs its automatic campaign in the first test module. Keep its
  literal COVERAGE_OBLIGATIONS = set() host and do not duplicate the known
  operation oracle, built-in checkers, or known-scope vector/coverage campaign.
- A host containing only that declaration is NOT a complete response for these
  residuals. Implement every requested assertion, classifier and stimulus as
  executable functions, and invoke them from a reachable @cocotb.test with
  @contract_coverage(). Additional residual test modules are allowed; list all
  executable modules in the regression plan. Metadata and helper names alone
  are not implementations.
- Independent residual tests start a Clock and initialize/reset the DUT before
  traffic. Drive or delegate the command/operand/output traffic needed by the
  residual through the supplied normative APIs and exact channel bindings.
  Such residual activation is allowed and required; it is not forbidden
  duplication of the separate known-scope campaign. Do not rely on a different
  cocotb test's clock, traffic, state, or future monitor samples.
- Observe public DUT signals concurrently before the specified trigger, require
  actual trigger evidence, and use the frozen request's exact parameters and
  coverage-bin names. Return and record classifications from observed evidence.
  Reuse the worklist's components without weakening the residual semantics.
- Copy the deterministic operation_coverage seed below; it covers only the
  known computation. Residual extension coverage still belongs in its own
  feature_extensions bundle and executed test.

DETERMINISTIC CODE-OWNED OPERATION_COVERAGE SEED
{code_owned_coverage_seed}
"""
        elif campaign_support["supported"]:
            automatic_ownership_text = f"""
CODE-OWNED AUTOMATIC CAMPAIGN (OVERRIDES GENERAL MANUAL-TB RULES BELOW)
---------------------------------------------------------------------
- This frozen contract is fully supported by verifier_tool. Python code owns the
  known operation golden model, directed and randomized vectors, ready/valid
  traffic, exact short/long input and output stalls, command legality, reset at
  every external job phase, abort/recovery, lifecycle assertions, and runtime
  coverage sampling. The pipeline appends the real executable cocotb test after
  your structured response.
- Do not duplicate that work in LLM source. Do not write another golden model,
  ready/valid driver, output collector, reset sequence, illegal-command test,
  backpressure loop, directed-vector loop, randomized loop, operation sampler,
  lifecycle checker, or manual coverage-intent ledger for the known scope.
- The response schema still requires one reference file and one test file. Emit a
  compact reference ownership marker and a compact test host containing exactly a
  module-level literal ``COVERAGE_OBLIGATIONS = set()``. No manual ``@cocotb.test``
  is needed: code installs the executable campaign before source validation.
- The response schema also still requires ``operation_coverage``. Copy the
  deterministic seed below for clarity. Code rebuilds all known points from the
  frozen feature list, so these declarations are not an LLM decision. Add source,
  observers, stimulus, or coverage only if the frozen Architect contract contains
  a genuinely non-code-owned feature; this contract contains none.
- Set verification_plan.randomized_test_count to at least the policy minimum and
  list the compact test host in every selected regression group. The generated
  runtime, not this declared number, proves that the randomized jobs executed.
- Later general rules about manually authored stimulus, bindings, checked-stimulus
  calls, status-signal references, and per-test ``@contract_coverage`` decorators
  apply only when this section says a feature is LLM-owned.

DETERMINISTIC CODE-OWNED OPERATION_COVERAGE SEED
{code_owned_coverage_seed}
"""
        elif campaign_support["any_operation_supported"]:
            supported_ops = sorted(
                name for name, info in campaign_support["operations"].items() if info["supported"]
            )
            arithmetic_only_blocked_ops = sorted(
                name for name, info in campaign_support["operations"].items()
                if not info["supported"]
                and info["protocol_lifecycle_supported"]
                and info["arithmetic_reasons"]
                and not info.get("lifecycle_extension_fields")
            )
            contract_extension_ops = sorted(
                name for name, info in campaign_support["operations"].items()
                if info.get("lifecycle_extension_fields")
                and info.get("known_scope_campaign_supported")
            )
            fully_blocked_lines = "\n".join(
                f"  - {name}: {'; '.join(info['reasons'])}"
                for name, info in sorted(campaign_support["operations"].items())
                if not info["supported"]
                and not info["protocol_lifecycle_supported"]
                # Operations that did not compile have their own section below.
                and not info.get("compile_blocked")
            )
            arithmetic_only_blocked_lines = "\n".join(
                f"  - {name}: {'; '.join(info['arithmetic_reasons'])}"
                for name, info in sorted(campaign_support["operations"].items())
                if name in arithmetic_only_blocked_ops
            )
            automatic_ownership_text = f"""
LLM-EXTENSION CAMPAIGN (PARTIAL -- PER-OPERATION BREAKDOWN BELOW IS EXACT)
--------------------------------------------------------------------------
- This contract has a mix of operations across three buckets, not just two.
  Use this exact breakdown; do not re-derive it yourself by re-reading the
  contract.
- Fully code-owned (do not write driving code, a golden model, a stimulus
  loop, or coverage bookkeeping for these -- the generated campaign already
  drives, checks, and samples coverage for them):
  {supported_ops}
- Arithmetic-blocked only -- protocol and lifecycle are still fully
  code-owned for these (reasons below name only ``operation_profile_not_executable``
  or ``llm_extension_features``, never protocol/lifecycle/shape): the
  generated campaign already drives real traffic through these operations'
  own channels and command/status signals and samples their
  channel/command/status coverage, exactly like a fully code-owned
  operation's -- do not write a protocol/lifecycle driver or declare their
  channel/command/status obligations. What you *do* still own for these:
  the golden model/correctness check itself (still reuse
  ``_contract_generate_operation_stimulus``/
  ``_contract_generate_random_operation_stimuli`` for stimulus and expected
  values if useful, but nothing here checks them automatically) and this
  operation's own arithmetic-concept coverage
  (``operation_coverage``/``COVERAGE_OBLIGATIONS`` for its ``scope ==
  "operation"`` obligations specifically):
{arithmetic_only_blocked_lines or "  (none)"}
- Contract-local lifecycle extension only -- the generated campaign preserves
  and executes every safe known sibling feature for these operations. Implement
  only the listed missing lifecycle policy fields through the exact extension
  worklist and feature_extensions bundle below; do not replace their existing
  protocol driver, arithmetic golden model, or unrelated lifecycle checks:
  {[(name, campaign_support['operations'][name]['lifecycle_extension_fields']) for name in contract_extension_ops] or '(none)'}
- Fully blocked -- protocol, lifecycle, or shape itself is the problem, so
  nothing here is automatic, including driving: own everything for these,
  exactly as the general manual-TB rules below describe:
{fully_blocked_lines or "  (none)"}
- ``operation_coverage`` for the code-owned concepts above (both the fully
  code-owned bucket and the arithmetic-only-blocked bucket's non-arithmetic
  obligations) is already synthesized for you -- copy the seed below; it
  silently omits any operation or concept this tool cannot yet own, so it
  never conflicts with what you add yourself. Do not hand-author
  ``operation_coverage`` entries duplicating what the seed already gives
  you, and do not declare the omitted ones in a test file's
  ``COVERAGE_OBLIGATIONS`` constant either -- the deterministic plan and
  this breakdown are the only source of truth for which IDs still need your
  bookkeeping.

DETERMINISTIC CODE-OWNED OPERATION_COVERAGE SEED (for the operations listed as fully code-owned above only)
{code_owned_coverage_seed}
"""
        elif (
            not context["frozen_architecture"]["architecture_contract"].get("operations")
            and context["frozen_architecture"]["architecture_contract"]
            .get("verification_scope", {})
            .get("operation_coverage_required") is False
            and context["frozen_architecture"]["architecture_contract"]
            .get("verification_scope", {})
            .get("operation_stimulus_ledger_required") is False
        ):
            automatic_ownership_text = """
PROTOCOL/LIFECYCLE-ONLY VERIFICATION (NO FROZEN OPERATIONS)
----------------------------------------------------------
- The frozen contract declares no operations and explicitly disables operation
  coverage and the operation stimulus ledger. Return ``operation_coverage: []``;
  do not invent an operation, an operation coverpoint, operation sampling bindings,
  a golden model, or an operation obligation.
- This does not disable protocol/lifecycle verification or extension authoring.
  Emit ordinary reachable cocotb tests for those domains and implement the exact
  extension worklist against real frozen DUT signals.
- The generated ``_contract_record_checked_stimulus`` wrapper is also the generic
  audited real-traffic record used to associate ``STIMULUS_COVERAGE_INTENTS`` with
  executed protocol/lifecycle scenarios. In this protocol/lifecycle-only case call
  it with ``operations=()``. That empty tuple creates no operation linkage and does
  not contradict the disabled operation ledger.
"""
        else:
            automatic_ownership_text = """
LLM-EXTENSION CAMPAIGN
----------------------
The frozen operation set is not completely executable by verifier_tool. Follow
the general manual-TB rules below only for the unsupported operation/features;
reuse every generated protocol/assertion/coverage helper that does apply.
"""
        if formula_coverage_concepts:
            automatic_ownership_text += f"""

SOLVER-COMPILED FORMULA-STAGE COVERAGE (VERIFIER OWNS THE INTENT)
----------------------------------------------------------------
- The Architect declared these formula DAG stages and Contract Review compiled
  their mathematics successfully: {formula_coverage_concepts}
- Add one same-named operation coverpoint for every listed stage with
  source=architect_extension. You choose reachable bins and declarative
  predicates from the frozen semantics.
- Do not write a formula observer or OPERATION_SAMPLING_BINDINGS entry for these
  points. verifier_tool samples the compiled stage output from the checked
  canonical golden trace.
- Every proposed bin must admit a legal input under the complete upstream DAG;
  do not infer reachability from the final formula alone. The deterministic gate
  calls generate_solver_compiled_stimulus_for_bin(...) for every predicate and
  rejects the whole candidate if even one bin is unreachable or inconclusive.
  Choose only bins for which that helper can solve and forward-check a witness.
"""
        if unrepresentable_operations:
            unrepresentable_lines = "\n".join(
                f"  - {item['name']} [{item.get('reason_code', 'unclassified')}; "
                f"{item.get('category', 'unclassified')}; owner={item.get('owner', 'unknown')}]: "
                f"{item['reason']}\n      resolution: {item.get('resolution_hint', 'n/a')}\n"
                f"      required lifecycle/operation features it blocks: "
                f"{', '.join(item.get('affected_feature_ids', [])) or 'none listed'}"
                for item in unrepresentable_operations
            )
            automatic_ownership_text += f"""
OPERATIONS THAT COULD NOT BE COMPILED (DISTINCT FROM "FULLY BLOCKED" ABOVE)
-------------------------------------------------------------------------------
- These operations could not be compiled into architect_operation_metadata, so
  nothing else in this section applies to them, even if it says "fully supported"
  above: no code-owned driver, checker, or coverage sampler exists for them.
- Each entry names its defect (reason_code), its category and who owns the fix.
  contract_error: the frozen contract is at fault and only the Architect can correct
  it -- you cannot fix it and must not work around it. tool_capability: the contract is
  valid but verifier_tool has no automatic path for it (an engineer adds support to
  verifier_tool; you never invent a lifecycle policy or protocol behavior on the
  tool's behalf).
- Their contract-required lifecycle obligations REMAIN in the deterministic plan
  (the operation.<name>.* IDs). They are not code-owned, so the deterministic
  comparison expects them in COVERAGE_OBLIGATIONS, and they are required: a bin nothing
  hits fails the run, reported under the blocker named in each entry. Their bins are
  sampled only by tool-owned monitors for compiled operations and no public API
  records hits for them from Verifier-authored code, so do not fabricate coverage or
  edit tool-owned code to close them; list the gap in known_verification_gaps.
- Author everything else for these operations by hand -- golden model, protocol
  driver, lifecycle checks -- exactly as the general manual-TB rules below describe,
  with zero code-owned help. Do not assume any generated protocol/lifecycle/coverage
  helper applies to these operations' own channels or status signals just because it
  applies to other operations sharing the same interface.
{unrepresentable_lines}
"""
        policy = context["verification_policy"]
        interface_signals = context["frozen_architecture"]["interface_contract"].get(
            "signals", []
        )
        required_status_signals: set[str] = set()
        if policy.get("require_completion_behavior_tests_when_defined"):
            required_status_signals |= signals_with_coverage_tags(
                interface_signals, {"completion"}
            )
        if policy.get("require_error_behavior_tests_when_defined"):
            required_status_signals |= signals_with_coverage_tags(
                interface_signals, {"error"}
            )
        required_status_text = ", ".join(sorted(required_status_signals)) or "none"
        declared_module_names = ", ".join(
            sorted(
                str(item["name"])
                for item in context["frozen_architecture"]["module_manifest"]["modules"]
            )
        ) or "none"
        generation_options = VerifierGenerationOptions.from_context(context)
        scope = context.get(SCOPE_KEY, {})
        extension_authoring = render_extension_authoring_guide(rag_enabled=generation_options.rag_enabled)
        extension_worklist = worklist_for_prompt(render_requested_extension_worklist(
            context["frozen_architecture"]["architecture_contract"],
            context["frozen_architecture"]["interface_contract"],
            rag_enabled=generation_options.rag_enabled,
            domains=(scope["domain"],) if scope else None,
        ))
        return f"""Create an independent executable verification environment for the frozen hardware contract.

{VerifierAgent._assertion_prompt_guidance(context)}

{automatic_ownership_text}

{extension_authoring}

API TRANSPORT FOR FEATURE EXTENSION MAPPINGS
--------------------------------------------
The strict response schema transports each free-form extension mapping as a JSON
string because provider schemas cannot express arbitrary object keys. Therefore:
- feature_extensions[].bindings is a JSON-encoded object string;
- assertion/coverage/stimulus.parameters are JSON-encoded object strings;
- coverage.bins[].predicate and stimulus.scenarios[].parameters are JSON-encoded
  object strings.
Use valid compact JSON such as {{"threshold_cycles": 12}} or {{}}. The runtime
decodes these strings back into the canonical mapping form before it validates or
persists the bundle. This transport rule does not change extension semantics.

EXACT CONTRACT-LOCAL EXTENSION WORKLIST
---------------------------------------
{extension_worklist}

FIRST-CANDIDATE COMPLETENESS CHECK
----------------------------------
- Make the initial test source executable and auditable, not a plan to finish later.
  Pair every STIMULUS_COVERAGE_INTENTS label with a real
  _contract_record_checked_stimulus call using that exact literal label after
  actually checked DUT traffic. Code adds a # STIMULUS comment only at a matching
  call; declaring an unexecuted intent is an error, not a formatting shortcut.
  Every intent entry needs at least one exact obligation ID in its targets;
  never include a convenient case with targets=[] merely to record it.
- Keep expected outputs derived from the independent oracle and observed outputs
  derived from accepted DUT transfers/status. Never pass the same constructed
  mapping as both expected and observed or copy planned configuration into an
  observed transaction without reading the accepted configuration handshake.
- Give every Verifier-authored bare assert its required feature comment before
  returning the first source. Pipeline-owned protocol/catalog assertions and their
  comments are inserted by code; do not duplicate them.
- Build the external transaction checker before recording a job: enforce the
  contract's accepted phase/count/order, persistent extra-stream-output rejection,
  and completion/error/reset association where the frozen contract requires them.
  A producer-generated beat count is not proof that no forbidden or extra DUT
  transfer occurred. Observe all accepted transfers and status pulses continuously
  across loading, compute, output, completion, idle and next-job boundaries.
- Explicitly read and assert each required completion/error role signal through
  dut.<exact signal name> or literal getattr(dut, "<exact signal name>") in the
  first TB. Dynamic tuple-driven getattr names do not establish that the correct
  required signal was ever checked.
- For packed command/configuration fields, calculate the active slice width and
  legality bound from the frozen default parameter values for this regression;
  do not silently reuse a GEMM-like fixed 4-bit nibble/8-bound convention when
  the selected contract has different parameter defaults.
- For unknown/novel points not handled by architect_operation_metadata, emit
  OPERATION_SAMPLING_BINDINGS as an inert module-level literal list (or an
  alias to inert literal containers). Spell out each entry. Do not build that
  list with a for-comprehension, function call, mutation, or runtime loop, even
  when the iterable happens to be a fixed tuple; the safe source extractor does
  not execute Python to discover bindings.
- Every binding's "point" must be the exact same literal coverpoint id string
  you declared for that point in operation_coverage; never invent, abbreviate,
  reformat, or re-derive a spelling in OPERATION_SAMPLING_BINDINGS. Copy it
  character-for-character from where you declared the coverpoint. This applies
  to every template, including channel_stall: declare the coverpoint in
  operation_coverage first, then bind it; a binding with no matching declared
  coverpoint is rejected even though the sampled data itself is code-owned.
- Each checked stimulus call must show label="<case_id>" as a literal directly
  in _contract_record_checked_stimulus(...). Do not hide its label behind a helper
  parameter or `label=label`: that prevents code from installing and auditing the
  per-case # STIMULUS comment even if the helper's callers pass literal strings.
- Do not define operation coverpoints with constant True/1 observers or with
  result-transfer presence as a proxy for arithmetic stage order, overflow,
  pre-activation sign, or accepted shape. Bind accepted operands/configuration
  and actual output state where the feature needs transaction evidence.
- Before claiming a stimulus label targets a channel-stall bin or operation
  boundary, construct the actual presented-valid plus not-ready overlap and the
  actual accepted values that make that target reachable. Otherwise narrow the
  label's target list and supply another directed case for the uncovered IDs.

INDEPENDENCE BOUNDARY
---------------------
- The envelope contains the original request, fixed verification policy, and frozen
  Architect artifacts only. Generated RTL and RTL Generator output are absent.
- Do not ask for RTL or infer expected behavior from implementation conventions.
- Generated Python may not use filesystem, subprocess, dynamic-import, or network
  capabilities. Deterministic Verilator/cocotb nodes execute your artifacts later.

DECISION OWNERSHIP
------------------
- Architect owns externally observable behavior: accepted commands, framing,
  arithmetic, output ordering, reset/error semantics, and any promised latency.
- Verifier owns coverage field names/types, predicates, reachable bin selection,
  helpers, stimulus distributions, and test scheduling. You must choose these from
  the frozen semantics; Architect need not supply an executable coverage schema.
  Map each mandated feature/concept to your own concrete transaction fields.
  For runtime-bound operation points (rule 18), Verifier selects static DUT
  connections; code owns value reads, type decoding and effective bin construction.
  Use separate dimension points for each relevant axis (for example M, N and K),
  not one M-only point claiming all dimension coverage. A matched feature name
  alone never establishes the correct observation source or numeric semantics.
- A handshake-driven test needs event ordering and transfer rules, not a fully
  specified cycle-by-cycle ready/arbitration schedule. Test the contract's partial
  order, count/order outputs on handshakes, and use finite watchdogs for deadlock.
  A test budget is not an invented exact latency promise. Do not assert an exact
  completion offset unless the contract promises one. Observe completion/error
  concurrently with traffic so a pulse is not missed while joining producers.
- For a declared bridge, keep cycle history at both visible boundaries. If the
  contract allows an already-registered downstream response on an abort/release
  edge but suppresses a newly arriving upstream response on that edge, use the
  prior upstream handshake and current downstream response samples to distinguish
  them; an internal registration marker is unnecessary. When required output-side
  address or outstanding bins are controlled indirectly through a declared input
  mapping, solve that mapping backward for legal input values and delay the
  testbench-driven response side to accumulate requests. The testbench must try the
  required scenario; the DUT's refusal to exhibit it is a coverage result, not a
  reason to ask Architect to guarantee that the test will pass.
- AXI single-beat framing does not make 4-KiB endpoint bins unreachable: choose a
  legal start address and transfer size so the one beat ends before or at the
  boundary. Separate sink READY schedules can make independently handshaken AW and
  W transfers complete address-first, data-first, or in the same cycle even when
  the DUT presents both VALID signals together. A contract-fixed sideband value
  still earns its declared zero/nonzero partition; ``fixed`` and ``nonzero`` do
  not conflict.
- The deterministic regression uses default elaboration: no compile-time parameter
  overrides. Declared parameter default expressions are the active bounds/config
  for this run; configurable parameters do not make their declared defaults
  ambiguous. Parameter sweeps are additional experiments, not implicit requirements
  of this run. Use ``execution_configuration`` when supplied for run provenance.
- Contract widths may be literal integers or symbolic SystemVerilog expressions.
  In generated cocotb, obtain an elaborated signal width with ``len(dut.signal)``;
  never pass a symbolic contract expression such as a parameter name or ``$clog2``
  expression to Python ``int()``.
- Apply legality rules to values representable by the declared encoding. Generate
  illegal encodable values when error behavior is defined; do not request behavior
  for values outside the physical port width unless an encoding defines them.
  For an unsigned field of width w, its encodings are 0..(2**w-1). If the default
  legal bound is smaller than that upper encoding, the over-bound illegal cases
  are representable: generate them. Never label your own proof of representability
  as ARCHITECTURE_CONFLICT or ask Architect to restate the same arithmetic.
  If a criterion says to exercise each over-bound value per dimension, vary one
  dimension at a time with the others legal. Do not infer a Cartesian product of
  all illegal combinations unless the contract explicitly requires it; that
  test-volume choice is Verifier-owned, not an Architect behavior conflict.
- Command acceptance and command legality are distinct: a handshake can accept an
  illegal command and lead to an error instead of creating a pending legal job.
  Read explicit transition rules together; a pending-legal-job rule does not cancel
  an explicitly defined accepted-illegal-command rule.
- Verification-scope flags are domain-local. A false
  ``operation_stimulus_ledger_required`` or ``operation_coverage_required`` value
  means that this design has no operation-domain ledger/coverage requirement; it
  does not suppress protocol or lifecycle extension tests. Implement each such
  extension in a normal reachable Verifier-owned cocotb test using exact frozen DUT
  signals and the extension bundle's three executable branches. Pipeline-managed
  components are installed/invoked automatically, while residual extension behavior
  belongs in that standalone test; no additional Architect callback or attachment
  contract is required.
- If you return ARCHITECTURE_CONFLICT, architecture_conflict.affected_modules must
  contain only exact names from module_manifest.modules[].name. The declared
  modules for this contract are: {declared_module_names}. Never put a test or
  reference file name/path there.
- Return ARCHITECTURE_CONFLICT only for an external behavior that genuinely needs
  an Architect choice to define expected results. Cite the exact conflicting or
  missing contract statements and the two incompatible observable outcomes. Do
  not escalate verifier-owned field names, prior-TB absence, helper structure,
  unpromised exact cycle timing, unrepresentable stimulus values, or limitations
  of this verification runtime's coverage/observer API. A per-point observer may
  independently reconstruct a complete job from clock-bound external signals
  and its own state; shared observer state or a new Architect job identifier is
  not required. If the current TB cannot do that, repair its bindings/observer
  or report a Verifier-owned gap, never ask Architect to change the DUT contract.
  Check arithmetic for any claimed exact-cycle contradiction: if your evidence
  concludes that the schedule and formula agree, do not emit a conflict. Genuine
  functional/protocol contradictions must still be reported; never invent them
  away merely to produce VERIFICATION_READY.

OUTPUT RULES
------------
1. Return VERIFICATION_READY with reference/test contents and a complete plan, or
   ARCHITECTURE_CONFLICT when an executable oracle requires a new Architect decision.
   If VERIFIER CONTEXT contains architect_resolution, treat it as Architect's
   authoritative answer to the cited prior question. Do not repeat that question;
   implement the resolved existing contract unless a distinct contradiction remains.
2. Reference paths may be foo.py or reference/foo.py; test paths may be bar.py or
   tests/bar.py. No nested/cross-owned paths.
   Every ``content`` field must contain the complete executable source. A comment,
   outline, summary, ellipsis, top-level placeholder exception, or promise of
   omitted code is invalid. Never mention omitted/placeholder test code in
   ``known_verification_gaps``: output the executable test instead.
   Response length, token budget, delivery format, or lack of prior source is never an
   architecture conflict. Keep helpers and prose compact, but emit every executable
   source file in full.
   The JSON source strings are saved verbatim and executed; no later agent fills
   in missing bodies. Prioritize compact complete test functions and helpers over
   coverage prose. Imports plus COVERAGE_OBLIGATIONS alone are never a test suite.
3. verification_plan.test_modules and regression_groups identify generated cocotb
   Python modules. Bare module names are preferred. If a pytest-style ``::test``
   selector is emitted, the runtime canonicalizes it to its owning cocotb module.
   Every test_files entry is an executable cocotb test module, included in this
   plan. Put shared utility/driver/checker functions with no cocotb test entrypoint
   in reference_files, alongside the reference model; import them from reference.
   A utility-only reference file needs no COVERAGE_OBLIGATIONS declaration.
   Use tests/test_<feature>.py for executable tests,
   reference/<feature>_common.py for shared helpers, and
   reference/<feature>_reference.py for the independent numerical model.
   Replace <feature> with a valid Python identifier; in a domain-scoped task use
   test_<domain>_<feature>.py, <domain>_<feature>_common.py and
   <domain>_<feature>_reference.py.
   For example, import a shared helper with
   ``from reference.filter_common import drive_inputs`` and list only
   ``test_filter`` in test_modules/full. Reference/common files must not register
   @cocotb.test entrypoints. Their syntax, imports, capability restrictions and
   reachable extension implementations are still checked; only test-specific
   coverage declarations and test registration requirements are excluded.
   A name ending in _common.py does not exempt executable tests from checks.
   Pass required values/callbacks explicitly into shared helpers. Tool-generated
   names in a test module are not automatically globals of a reference module;
   do not import the test module back into its helper or assume such injection.
   Keep custom sampling observers named by OPERATION_SAMPLING_BINDINGS, and
   their pure observer helpers, as local synchronous definitions in the owning
   test module: the observer API inspects those local bodies. This is an explicit
   API requirement, not an ordinary shared driver/checker helper. Do not move
   an observer into reference_files or replace it with an imported alias.
4. Full regression contains every generated test module and meets the randomized
   transaction minimum with a deterministic seed.
5. verification_plan.timeout_seconds is the wall-clock budget for the whole
   regression and must satisfy the policy minimum; tests need separate simulation
   timeouts/bounded waits.
6. Use cocotb 2.x APIs: cocotb.start_soon(), and SimTimeoutError from cocotb.triggers.
   Start the contract clock once per test with a free-running
   ``cocotb.clock.Clock(...).start()`` task. Do not implement a tick helper by
   writing the DUT clock directly because the trusted coverage monitor observes the
   same edge. Every ``@cocotb.test`` decorator must include finite literal
   ``timeout_time`` and ``timeout_unit`` arguments.
7. For ready/valid input sources, randomized throttling may delay presenting a beat,
   but once valid=1 for a beat, keep valid=1 and payload stable until ready&&valid.
   Deasserting valid after a recorded handshake is legal, including inside a loop;
   dropping it while a presented beat is still stalled is illegal.
   Respect cocotb scheduling phases when checking a synchronous transfer: drive
   ready/valid during the inactive half-cycle and snapshot valid/ready/payload in a
   stable pre-active-edge phase. With the rising-edge contract clock, use
   ``FallingEdge`` to drive, then a small sub-half-cycle ``Timer`` to settle/sample,
   then ``RisingEdge`` to commit that recorded transfer. Keep values stable from
   the pre-edge snapshot through the active edge. ``RisingEdge`` alone is not a
   portable pre-evaluation snapshot in Verilator. A coroutine that writes any
   ``dut.<signal>.value`` must not
   also await ``ReadOnly()``; keep active drivers and ReadOnly monitors in separate
   coroutines. Use ``ReadOnly`` in a read-only observer, or a small sub-cycle Timer
   in a driver, to inspect registered outputs caused by
   that transfer. Never decide whether a handshake occurred from post-edge values,
   because a compliant registered producer may already have cleared valid. Do not
   write DUT inputs while in the ReadOnly phase.
   If a coroutine first discovers ``valid`` only after the current FallingEdge (for
   example after a Timer or ReadOnly observation), it is too late to change
   ``ready`` for that same upcoming active edge. Hold the existing ready value
   through the rising edge and schedule the release immediately after the next
   awaited FallingEdge. Never create a stall-release handshake by writing ready in
   the middle of a half-cycle; the contract-generated TB block intentionally
   captures the pre-active-edge transaction state once for assertions and coverage.
   When a test assigns a DUT input and also needs a local expected/held value, retain
   the Python value that was assigned (or explicitly settle before reading it back);
   do not assume an immediate simulator-handle read reflects a same-delta write.
   Also derive cross-channel consumption order from the frozen scheduling and channel
   ordering contracts. If the DUT may alternate readiness between two input streams
   in one phase, never await all beats of stream A before starting stream B: either
   launch independent producer coroutines with ``cocotb.start_soon`` and await both,
   or drive the exact interleaved contract order. A sequential all-A-then-all-B
   driver can deadlock even when each individual ready/valid helper is correct.
   A sequence of separate memory-mapped reads is not an atomic snapshot unless the
   contract explicitly says so. A job may complete between legal reads; validate
   each transfer against the lifecycle state observable for that transfer rather
   than requiring all independently read registers to show one historical version.
8. Treat each signal's explicit ``role``, ``semantic_class``, and ``channel`` plus
   each channel's ``protocol_profile`` as authoritative. Do not classify signals by
   spelling or fuzzy matching. Combine taxonomy coverage tags to derive generic
   protocol obligations; use contract semantic text for design-specific behavior.
9. If completion/error behavior is defined and required by policy, generated tests
   must actually reference and check the signals carrying those roles. For this
   contract the exact required status signal names are: {required_status_text}.
   Test code must read and assert each one through ``dut.<exact_name>`` or a literal
   ``getattr(dut, "<exact_name>")`` (explicit aliases such as ``self.dut = dut``
   are supported); mentioning it only in prose is insufficient.
10. Each test file must declare the obligation IDs it implements in both its
    structured ``coverage_obligations`` field and exactly one module-level literal
    ``COVERAGE_OBLIGATIONS`` collection. Across all test files, implement every ID
    from the DETERMINISTIC INTERFACE COVERAGE PLAN plus every ID created by your
    ``operation_coverage`` entries, and claim no other ID. Copy generated IDs
    byte-for-byte: ``operation.`` is a required prefix and must never be shortened
    to ``op.`` or otherwise paraphrased.
11. Use only contract-declared top-level signals and preserve verifier independence.
12. Import ``contract_coverage`` from ``multigent.verifier_tool`` and decorate
    every cocotb test with ``@contract_coverage()`` directly below
    ``@cocotb.test()``. Code appends one immutable, visibly marked block to each
    saved TB after your response. It snapshots every declared interface signal once,
    executes taxonomy-owned protocol assertions, supplies the catalog-operation
    result assertion wrapper, and passes that same snapshot to cocotb-coverage.
    Do not define names beginning ``_contract_generated_``, ``_contract_record_``,
    or ``CONTRACT_`` and do not create another coverage clock observer. Tests must
    drive traffic that hits every
    required bin. Do not call tracker internals or declare hits manually. A zero-hit
    required bin makes regression fail.
13. Populate ``operation_coverage`` for every frozen contract operation. For a
    taxonomy feature, the feature selection and resulting cocotb-coverage object
    are code-enforced; supply only the contract-specific observed field, reachable
    bins, and static DUT binding needed to instantiate it. For a feature absent
    from the taxonomy, add a ``llm_extension`` point and its custom observer.
    When an operation's
    ``kind`` exactly matches a catalog alias, use that family. When Architect used
    a generic kind such as ``compute``, infer the closest family from the frozen
    operation semantics. If Architect declared a novel family, preserve that exact
    family and implement every explicit contract feature.
    Implement every ``features`` concept with source ``baseline`` and every
    ``feature_extensions`` concept with source ``architect_extension``. Implement
    every formula-defined arithmetic DAG stage as a same-named concept with source
    ``architect_extension``. Choose its bins and declarative predicates here; do
    not write a duplicate formula observer or sampling binding, because code samples
    the Contract Reviewer-compiled stage output from the checked canonical trace.
    Implement
    every selected known family's baseline concept exactly
    once or with multiple useful coverpoints; never downgrade a baseline concept
    to ``llm_extension``. Add further design-specific points with source
    ``llm_extension`` whenever the frozen semantics, dimensions, modes, numeric
    behavior, or acceptance criteria expose an important case absent from the
    baseline. Bins use only the schema's declarative ``op`` plus ``args``
    predicates: one arg for comparisons, two for between/modulo, one or more for
    one_of, and an empty array for truthy/falsy. Every bin must be reachable by at
    least one legal concrete transaction under the frozen contract and the test
    suite should target it, but missing hits alone do not invalidate a correct
    assertion or meaningful coverage definition. Never create placeholder, inapplicable,
    impossible, or deliberately unsampled bins. Catalog starter-bin labels are
    examples, not a checklist: do not copy a starter bin merely because it appears
    in the catalog. When a mandatory baseline concept is fixed rather than
    configurable in this contract (for example, every lane is always active because
    there is no predication control), represent that concept with exactly one
    meaningful reachable bin for the fixed behavior; do not invent none/some modes,
    duplicate predicates under different names, or list the absent modes as known
    gaps. If mathematical overflow is impossible under the contract's numeric
    bounds, cover reachable accumulator magnitude boundaries instead. Baseline
    concept names are mandatory, but catalog starter-bin labels and counts are not.
    For a selected catalog optional concept, use its starter bins only when they are
    reachable. Its result checking is supplied by the code-owned catalog assertion
    wrapper. If the frozen
    semantics expose an important feature absent from the optional pool, retain the
    Architect extension and design an equivalent explicit check rather than dropping
    it.
    Self-check each predicate's legal positive and near-miss witnesses. Keep this
    feasibility evidence separate from runtime hits; randomized ready deassertion
    is not proof that valid overlapped it for the required duration. Do not add
    runtime assertions requiring a particular bin to be hit.
14. Do not import or call ``sample_operation`` or raw ``record_stimulus``; the
    generated wrapper owns both ledger operations. After each real accelerator job has
    completed, and before moving to the next job, call the helper inserted by code:
    ``stimulus_id = _contract_record_checked_stimulus(
    "directed" | "randomized",
    {{<exact input data_object name>: <accepted logical input values>, ...}},
    {{<exact output data_object name>: <independent golden logical values>, ...}},
    {{<exact output data_object name>: <actually observed logical values>, ...}},
    operations=("<exact contract operation name>", ...),
    label="<useful case name>")``.
    If the frozen contract declares zero operations and explicitly disables both
    operation coverage and the operation stimulus ledger, use ``operations=()``.
    The wrapper then records only the executed protocol/lifecycle scenario for
    stimulus-intent auditability and creates no operation sample or linkage.
    For functional jobs, expected and observed contain ONLY the complete output
    data objects with identical structure and exact frozen names; inputs belong
    only in stimulus. Do not copy accepted inputs, status, frame counts or labels
    into expected/observed. Check framing, completion, status and counts in their
    dedicated assertions, outside numerical equality. The code-owned wrapper
    performs the taxonomy-feature comparison before it records anything. The three
    mappings must be JSON-serializable and contain concrete values used or observed
    for that checked job; do not store only category labels, seeds, or coverage
    fields. For functional jobs, key accepted operands by the exact ``data_object``
    names shown in ``architect_operation_metadata`` (legacy short aliases are only
    a compatibility path). For a code-owned known operation, obtain numeric vectors
    from ``_contract_generate_operation_stimulus(operation_name, concept, bin_name)``
    and randomized jobs from
    ``_contract_generate_random_operation_stimuli(operation_name, count, seed=...)``.
    These return canonical ``stimulus`` and ``expected`` mappings already checked
    against the same classifier; drive their stimulus through the real protocol,
    independently capture DUT outputs, and pass literal top-level dicts whose values
    come from those mappings into the checked-stimulus call. Do not copy or rewrite
    the GEMM arithmetic merely to choose known-feature vectors. A reported
    ``unreachable`` bin is not a coverage target; ``metadata_missing`` requires a
    contract correction and ``llm_extension_required`` is the explicit fallback for
    novel semantics. The inserted helper validates transaction completeness,
    assembles the canonical job, computes known-feature evidence, and links every
    participating operation to the checked stimulus. Do not import or call
    ``sample_operation`` or raw ``record_stimulus`` yourself. The operation names
    tuple and case label must be
    literals in source; mapping values and the stimulus-kind value may be runtime
    expressions. The coverage runtime accepts only ``directed`` or
    ``randomized`` labels. The kind used by a sample must match its recorded
    stimulus. It enforces the policy minimum from actual randomized stimulus ledger
    records, not from the number of operation hooks (one composed job can have many
    operation hooks). Execute at least the policy's randomized transaction minimum.
    Do not emit synthetic coverage-only samples or record a stimulus that did not
    pass the code-owned comparison. Every operation point is sampled
    by the same clock observer through reusable or custom observation code; see rule 18.
    A composed accelerator job may contain several contract operations without
    exposing a separate handshake for each internal stage. In that case, the
    accepted external job is the real transaction for all of those operations;
    list every participating exact operation name in the helper's literal tuple.
    Absence of internal stage handshakes is not
    an architecture conflict and does not require new top-level signals.
15. When ``coverage_closure_review`` is present, use its ``covered_bins``,
    ``missing_bins``, ``bin_hits``, ``missing_bin_definitions``, and
    ``stimulus_summary`` together. Preserve valid
    prior checks, add new legal cases that target the missing bins, and avoid simply
    replaying the same stimulus distribution. Exact prior inputs and expected values
    are intentionally not included in the prompt; use the existing generator source,
    seed/count metadata, and summarized operation-field distributions. Never edit hit
    counts or claim a hit without DUT traffic.
    Recheck each unhit predicate for a contract-legal witness. Trust a Z3
    OperationSolverDAG.generate() witness confirmed by independent concrete
    replay as reachability evidence, not as an observed hit. Register it with
    record_operation_solver_result(operation_name, point_id, bin_name, result)
    from multigent.verifier_tool inside the active @contract_coverage test;
    the result must be the actual SolverTargetResult. If it remains unhit,
    investigate encoding, accepted transfers, ordering, reset/job association
    and sampling rather than declaring the SAT target impossible. For other
    cases, derive legal stimulus and refine it using the actual simulation
    results. Subset UNSAT, unknown and timeout do not prove unreachability.
    Prefer stimulus changes first. If contract and runtime evidence demonstrate
    a coverage, observer, checker or golden-model defect, repair that Verifier-owned
    code too and explain the evidence. Preserve required semantics and scenarios;
    never weaken an obligation or alter expected results merely to match the DUT.
16. Collect the selected taxonomy family's behavioral evidence for the code-owned
    comparison, not merely coverage labels. Count actual accepted operands and
    outputs; producer loop counts alone cannot detect forbidden-phase or extra input
    consumption. Keep observed output accounting active after the expected final
    beat through completion/idle/next-job boundaries, subject to the frozen reset or
    abort semantics. Put those actual observations into the observed transaction
    passed to ``_contract_record_checked_stimulus``. The code-owned protocol monitor
    separately checks reusable protocol properties. Only a contract feature absent
    from the taxonomy may require a Verifier-authored custom assertion. Never use an
    always-True fallback when required observed evidence is absent.
17. When ``assertion_definition_review`` is present, repair its concrete coverage
    or assertion findings using the complete previous_verifier_output. Preserve
    valid checks and stimulus constructions; fix any specifically invalid or
    unreachable stimulus-intent mapping or producer sequence identified by the
    review, without redesigning unrelated stimulus. Wire in the corrected
    checker. The review does not assess actual
    bin hits or traffic activation. Additional points within an existing taxonomy
    class and pool-missing llm_extension points are allowed. Genuine unresolved
    external semantics may still return ARCHITECTURE_CONFLICT with exact evidence;
    missing observer association or coverage helper structure is not external
    semantics and must stay in Verifier repair.
18. ``architect_operation_metadata`` identifies known concepts whose adapter,
    canonical-job assembler, and classifier are owned by verifier_tool. Do not
    declare ``OPERATION_SAMPLING_BINDINGS`` or custom observers for those concepts;
    the checked-stimulus helper supplies their evidence after the central golden
    comparison passes. For every remaining unknown or novel operation coverage
    point, declare literal module-level ``OPERATION_SAMPLING_BINDINGS`` connection
    metadata. Do not implement its own
    clock/task observer or call a sampler for these points: @contract_coverage starts the
    trusted observer. Each binding references an existing operation coverpoint;
    reusable template generates effective bins; a custom observer retains your
    feature-specific bin predicates. Keep the point's concept/source and coverage ID.
    Example for the dimension named M packed in an accepted command:
    OPERATION_SAMPLING_BINDINGS = [{{
      "operation": "<exact operation name>", "point": "<local coverpoint id>",
      "template": "dimension", "event": "transfer", "channel": "<command channel>",
      "fields": {{"value": {{"signal": "<declared command signal>", "lsb": 0, "width": 3}}}},
      "dimension": "<exact contract dimension name>"
    }}]
    These names/bit locations are examples, never fixed architecture conventions.
    Field sources may alternatively use {{"channel": "<channel>", "role": "payload"}}
    plus optional lsb/width. Event=transfer uses declared valid/ready roles;
    For integer_operand, omit fields only if that channel has exactly one payload
    whose literal width and signedness exactly match the named contract data_type;
    code binds that whole signal by role. For boolean_mode, omit fields only for
    exactly one unsigned one-bit whole payload. Otherwise declare the exact
    signal/slice yourself: code never guesses packed fields or symbolic widths.
    event=clock observes an explicitly clock-sampled/combinational interface and
    must omit channel. Optional guards are [{{"field": <field source>, "equals":
    <contract encoding>}}] for selecting the intended operation on a shared channel.
    Choose sources, mode encodings, types and tile parameters from frozen semantics.
    For tile_shape, fields maps exact dimension names to sources and tile_parameters
    maps those names to declared positive-literal-default tile parameters.
    For integer_operand, data_type references a contract integer type and the selected
    field width must match it. For integer_add_overflow, fields has a/b, operand_types
    maps a/b to declared types, and result_type names the declared result type; it
    covers an input scenario, never asserts correct result/flag handling.
    boolean_mode/discrete_mode use legal_values containing applicable contract
    encodings; do not invent a disabled mode when only enabled is possible.
    channel_stall needs a top-level "channel" key and no "fields" or "observer" key:
    {{"operation": "<exact operation name>", "point": "<local coverpoint id>",
    "template": "channel_stall", "channel": "<declared channel>"}}. There is no
    per-binding "observer" key for this template, as a string or as an object: the
    runtime's own trusted stall tracker measures actual stalls through release
    directly from the named channel, not planned ready delays and not a
    Verifier-supplied function. Only template="custom" ever takes an "observer" key.
    For any feature/encoding without an appropriate reusable template, use
    template="custom", observer="observe_name",
    event/channel/guards and fields describing actual DUT observations. Implement
    a local synchronous def observe_name(values, state) with exactly two arguments,
    no decorators/defaults, no awaits, no drivers and no hit/coverage API calls.
    Runtime passes a read-only mapping of actual bound fields and a per-point state
    dictionary, reset at test/reset boundaries. Return a finite scalar observation
    or None until the relevant observed event/job is complete. Optional field_types
    maps field names to contract integer types for signed decoding. Pure local
    helper functions are allowed; derive observations only from supplied DUT values,
    prior observed state and contract constants, never planned stimulus or a claimed
    True label. Use clock events with explicitly bound valid/ready/config/completion
    fields to track multi-channel or composed jobs; you need not invent internal ports.
    When a feature needs A/B/bias/shape and result association, bind all necessary
    external fields to that point's clock event and maintain its own accepted-job
    state. Multiple points may independently track the same job; do not require
    a shared state between points or a contract-visible job-ID signal.
    Your custom value classification and bins remain generated and definition-reviewed.
    New features/families require no runtime registry edit and are not prohibited.
    The generated checked-stimulus wrapper owns operation-ledger linkage.
    Definitions/connection metadata are reviewed before simulation; actual hits
    remain a simulation outcome. Catalog operation assertions are pipeline-owned;
    only taxonomy-missing feature assertions are Verifier-authored.
19. Make stimulus intent and Verifier-owned assertions auditable in the saved TB.
    Declare one statically resolvable ``STIMULUS_COVERAGE_INTENTS`` list per test
    file whose entries contain exactly
    ``label`` and ``targets``. Across all files, the targets must contain every exact
    interface and operation obligation at least once and no unknown ID. Pipeline
    code emits the literal, stimulus section, and ``# STIMULUS [case_id]`` comments
    into the saved TB; do not write those comments yourself. Pass case_id as a
    literal ``_contract_record_checked_stimulus(..., label="case_id")``. Keep the
    exact ``# === LLM-GENERATED OPERATION ASSERTIONS ===`` section even when it is
    empty. Use it only for taxonomy-missing features: put
    ``# LLM-GENERATED OPERATION ASSERTION [feature]`` immediately above each custom
    ``assert`` and give it a failure message containing the relevant concrete
    inputs/configuration, expected and observed values, and DUT signal names. Never
    duplicate a catalog-feature assertion. The review receives actual stimulus source and rejects omitted
    features or mappings that cannot exercise the claimed bins/assertions. Comments
    and metadata never count as a hit; simulation remains authoritative.

SIGNAL ROLE TAXONOMY
--------------------
{signal_roles}

INTERFACE SEMANTICS AND PROTOCOL PROFILES
-----------------------------------------
{interface_semantics}

DETERMINISTIC INTERFACE COVERAGE SEED
-------------------------------------
The following tags were computed by code from the frozen taxonomy fields. Cover
applicable tags and explain any inapplicable tag in ``known_verification_gaps``.

{coverage_seed}

DETERMINISTIC INTERFACE COVERAGE PLAN
-------------------------------------
This authoring view contains every obligation and bin, but applicability is already
decided by code. Only bins with ``required: true`` (equivalently
``applicability.status: required_reachable``) belong to the required coverage
denominator and need directed/randomized witnesses. Bins marked inapplicable,
proven_unreachable, diagnostic-only, or ``required: false`` must not be targeted,
do not need hits, and are not verification gaps. An obligation ID with a mixture of
required and non-required bins is satisfied by its required bins; never ask
Architect to reinterpret this code-owned status.
Copy ``coverage_obligation_ids_to_declare`` byte-for-byte into the union of generated
``COVERAGE_OBLIGATIONS`` declarations. Only IDs in
``obligation_ids_with_required_bins`` need a stimulus witness; IDs absent from that
second list still remain declared for traceability but have no required hit. There
is no hidden channel-binding artifact: ``binding_authority`` points to the frozen
interface's exact channel/signal entries. If a work item's
``required_reuse_component_ids`` list is empty, no reusable helper invocation or
helper binding map is required for that extension.

{coverage_plan}

OPERATION COVERAGE FAMILY CATALOG
---------------------------------
These are minimum concepts for recognized common accelerators. You must instantiate
them with contract-specific fields and bins, then add llm_extension points where the
contract requires more coverage.

{operation_catalog}

RUNTIME OPERATION SAMPLING TEMPLATES
-----------------------------------
Use these supported observation templates instead of planned stimulus values or
self-declared behavior labels. Static bindings do not include stimulus payloads.

{sampling_catalog}

VERIFIER CONTEXT
----------------
{serialized}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the independent Verifier Agent")
    parser.add_argument("--request", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--architecture-dir", type=Path, default=WORKSPACE_ROOT / "architecture")
    parser.add_argument("--model", default=None)
    parser.add_argument("--api-mode", choices=["responses", "chat_completions"], default=None)
    add_generation_arguments(parser)
    parser.add_argument("--max-generation-calls", type=int, default=None,
                        help="Bound structured generation requests; forces one transport attempt per request.")
    args = parser.parse_args()
    context = build_verification_context(
        user_request=args.request,
        architecture_dir=args.architecture_dir,
    )
    options = options_from_arguments(args)
    agent = VerifierAgent(model=args.model, api_mode=args.api_mode,
                          **options.as_dict(), max_generation_calls=args.max_generation_calls)
    if args.max_generation_calls is not None:
        agent.config = replace(agent.config, structured_attempts=1)
    result = agent.run(context, run_id=args.run_id)
    print(json.dumps({
        "status": result["status"],
        "top_module": result["verification_plan"].get("top_module"),
        "test_modules": result["verification_plan"].get("test_modules", []),
        "randomized_test_count": result["verification_plan"].get("randomized_test_count", 0),
        "architecture_conflict": result["architecture_conflict"],
    }, indent=2))


if __name__ == "__main__":
    main()
