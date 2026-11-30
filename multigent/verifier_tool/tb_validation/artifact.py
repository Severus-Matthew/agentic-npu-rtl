"""Validate a prepared verifier candidate and its frozen input contract."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from multigent.verifier_tool import (
    OperationSamplingError,
    automatic_campaign_support,
    build_architect_operation_metadata,
    build_extension_coverage_plan,
    build_feature_extension_manifest,
    build_interface_coverage_plan,
    canonicalize_operation_obligation_claim,
    code_owned_obligations_for_supported_operations,
    effective_operation_coverage,
    interface_vocabulary_extensions,
    merge_coverage_plans,
    operation_plan_for_tests,
    validate_architect_extension_requests,
    validate_architecture_operation_features,
    validate_contract_generated_block,
    validate_frozen_operation_scope,
    validate_interface_semantics,
    validate_interface_signal_roles,
    validate_operation_coverage,
    validate_verifier_authored_structure,
    validate_verifier_extension_bundles,
)
from multigent.verifier_tool.operation.stimulus.assessment import Z3AssessmentError, validate_z3_assessment
from multigent.verifier_tool.orchestration.instrumentation import strip_contract_generated_block

from .coverage_contract import (
    extract_coverage_obligations,
    validate_generated_accessor_bindings,
    validate_operation_coverage_sampling,
    validate_runtime_coverage_instrumentation,
)
from .errors import ArtifactValidationError
from .source import (
    _owned_python_modules,
    normalize_plan_test_modules,
    safe_python_filename,
    validate_cocotb_phase_safety,
    validate_python_content,
    validate_required_signal_coverage,
)
from .validator import coverage_obligation_mapping_diff

def validate_context(context: Mapping[str, Any]) -> None:
    required = {"user_request", "verification_policy", "frozen_architecture", "provenance"}
    missing = sorted(required - set(context))
    if missing:
        raise ArtifactValidationError(f"Verifier context missing required fields: {missing}")
    provenance = context["provenance"]
    if not isinstance(provenance, Mapping):
        raise ArtifactValidationError("Verifier provenance must be a mapping")
    if provenance.get("includes_generated_rtl") is not False:
        raise ArtifactValidationError("Independent Verifier context must exclude generated RTL")
    if provenance.get("includes_rtl_generator_output") is not False:
        raise ArtifactValidationError("Independent Verifier context must exclude RTL Generator output")
    frozen = context["frozen_architecture"]
    if not isinstance(frozen, Mapping):
        raise ArtifactValidationError("Verifier frozen_architecture must be a mapping")
    needed = {"architecture_contract", "interface_contract", "module_manifest", "acceptance_criteria"}
    missing_artifacts = sorted(needed - set(frozen))
    if missing_artifacts:
        raise ArtifactValidationError(f"Verifier context missing frozen artifacts: {missing_artifacts}")
    extension_errors = validate_architect_extension_requests(
        frozen["architecture_contract"], frozen["interface_contract"]
    )
    try:
        role_extensions, semantic_extensions = interface_vocabulary_extensions(
            frozen["architecture_contract"]
        )
    except ValueError:
        role_extensions, semantic_extensions = {}, {}
    role_errors = validate_interface_signal_roles(
        frozen["interface_contract"], role_extensions=role_extensions
    )
    semantic_errors = validate_interface_semantics(
        frozen["interface_contract"],
        role_extensions=role_extensions,
        semantic_class_extensions=semantic_extensions,
    )
    operation_errors = validate_architecture_operation_features(
        frozen["architecture_contract"]
    )
    if role_errors or semantic_errors or operation_errors or extension_errors:
        raise ArtifactValidationError(
            "Verifier received an invalid taxonomy contract: "
            + "; ".join(
                role_errors + semantic_errors + operation_errors + extension_errors
            )
        )



def z3_assessment_report(result: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return validate_z3_assessment(result, context)
    except Z3AssessmentError as exc:
        raise ArtifactValidationError(str(exc)) from exc



def validate_prepared_result(
    *, result: Mapping[str, Any], context: Mapping[str, Any],
    review_notes: list[str] | None = None,
) -> None:
    if isinstance(context.get('stimulus_only_baseline'), Mapping):
        from multigent.verifier_tool.tb_validation.stimulus_patch import validate_stimulus_only_patch
        validate_stimulus_only_patch(context['stimulus_only_baseline'], result)
    baseline = context.get("stimulus_first_baseline")
    review = context.get("deterministic_validation_review")
    if isinstance(baseline, Mapping) and isinstance(review, Mapping):
        from multigent.verifier_tool.tb_validation.result_regression import validate_result_check_regression
        validate_result_check_regression(baseline, result, review.get("runtime_evidence"))
    status = result["status"]
    references = list(result["reference_files"])
    tests = list(result["test_files"])
    plan = result["verification_plan"]
    operation_coverage = list(result["operation_coverage"])
    conflict = result["architecture_conflict"]
    manifest = context["frozen_architecture"]["module_manifest"]
    top = str(manifest["top"])
    module_names = {str(item["name"]) for item in manifest["modules"]}

    if status == "ARCHITECTURE_CONFLICT":
        if references or tests:
            raise ArtifactValidationError("ARCHITECTURE_CONFLICT must not emit verification Python files")
        if not isinstance(conflict, Mapping):
            raise ArtifactValidationError("ARCHITECTURE_CONFLICT requires structured conflict details")
        self_invalidating = " ".join(
            str(conflict.get(field, "")).lower()
            for field in ("category", "issue", "evidence", "requested_architect_decision")
        )
        conflict_category = re.sub(
            r"[^a-z0-9]+",
            "_",
            str(conflict.get("category", "")).strip().lower(),
        ).strip("_")
        if conflict_category == "missing_observation_binding" and any(
            phrase in self_invalidating
            for phrase in (
                "required_observations",
                "transaction_trace",
                "cycle_trace",
                "observation binding",
            )
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT asks Architect to define a Python "
                "trace schema for required_observations. Observation names and "
                "observable semantics come from the frozen request, but the "
                "Verifier owns the local record shape: derive transaction_trace "
                "and cycle_trace directly from the declared DUT signals and clock "
                "edges, bind those runtime objects in feature_extensions, and "
                "continue generation without changing the hardware contract."
            )
        if conflict_category == "missing_executable_contract_artifacts" or any(
            phrase in self_invalidating
            for phrase in (
                "verifier source skeleton",
                "helper insertion contract",
                "pipeline-generated code shape",
                "metadata-only extension manifest",
            )
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT asks Architect for a Verifier "
                "source skeleton or pipeline helper implementation. On initial "
                "generation the Verifier must author complete independent Python "
                "files from the frozen observable contract; verifier_tool installs "
                "its generated monitor/helper block afterward. Follow the documented "
                "helper call signatures only when the contract's verification scope "
                "requires them, and continue without changing the architecture."
            )
        if conflict_category == "coverage_contract_conflict" and any(
            phrase in self_invalidating
            for phrase in (
                "required_reachable",
                "inapplicable",
                "diagnostic-only",
                "all listed bins",
                "obligation fulfillment",
            )
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT asks Architect to choose how "
                "deterministic coverage applicability is interpreted. The plan "
                "is authoritative: only bins with required=true "
                "(required_reachable) enter the required denominator. "
                "inapplicable, proven_unreachable, and diagnostic-only bins are "
                "not stimulus targets and do not become known verification gaps. "
                "Implement and target the required bins and continue without "
                "changing the frozen architecture."
            )
        if conflict_category in {
            "coverage_contract_inconsistency",
            "coverage_contract_contradiction",
        } and any(
            phrase in self_invalidating
            for phrase in (
                "single_beat",
                "4k-boundary",
                "write-channel ordering",
                "write channel order",
                "write_channel_order",
                "address_first",
                "data_first",
                "awready",
                "wready",
                "sideband nonzero",
                "fixed-value constraints",
            )
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT incorrectly treats constrained "
                "AXI behavior as unreachable coverage. A single-beat transfer "
                "can end before or exactly at a 4-KiB boundary by choosing its "
                "legal start address and size. Independent AWREADY/WREADY "
                "schedules control address-first, data-first, and same-cycle "
                "handshake order even when DUT valids are concurrent. A fixed "
                "sideband value satisfies its declared zero/nonzero partition; "
                "fixed and nonzero are not contradictory. Follow the resolved "
                "required bins and continue without changing the contract."
            )
        if conflict_category == "missing_contract_bindings" and any(
            phrase in self_invalidating
            for phrase in (
                "required obligation id",
                "reduced required-id manifest",
                "helper binding objects",
                "channel binding maps",
                "verifier-owned derivation",
            )
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT asks Architect for coverage-ID "
                "or helper binding artifacts already supplied by verifier_tool. "
                "Copy coverage_obligation_ids_to_declare exactly; target bins "
                "only for obligation_ids_with_required_bins. The frozen "
                "interface channel/signal taxonomy is the binding authority. "
                "Call only required_reuse_component_ids through their supplied "
                "call_contract; when that list is empty, author contract-local "
                "code against exact DUT signals and request no hidden map."
            )
        if conflict_category == "contract_integration_conflict" and any(
            phrase in self_invalidating
            for phrase in (
                "operation_stimulus_ledger_required=false",
                "operation stimulus ledger",
                "standalone cocotb tests",
                "pipeline callback api",
                "extension test attachment contract",
            )
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT incorrectly applies an "
                "operation-domain scope flag to a protocol/lifecycle extension. "
                "operation_stimulus_ledger_required=false and "
                "operation_coverage_required=false disable only operation-domain "
                "artifacts. Author a reachable standalone cocotb test for the "
                "extension against the frozen DUT signals. Pipeline-managed "
                "components stay automatic and need neither a manual call nor a "
                "new Architect callback/attachment contract."
            )
        if conflict_category == "contract_rule_conflict" and (
            "no operations" in self_invalidating
            or "operations is empty" in self_invalidating
            or "operations are empty" in self_invalidating
        ) and any(
            phrase in self_invalidating
            for phrase in (
                "operation_coverage_required=false",
                "operation_stimulus_ledger_required=false",
                "checked-stimulus",
                "operation linkage",
            )
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT mistakes a vacuous/no-operation "
                "requirement for a contract contradiction. With no frozen "
                "operations and both operation scope flags false, return an empty "
                "operation_coverage list and create no operation points. Protocol/"
                "lifecycle tests still record audited real traffic through "
                "_contract_record_checked_stimulus with operations=(), which "
                "creates no operation linkage and needs no Architect decision."
            )
        if conflict_category == "missing_observable_contract_detail" and (
            any(
                phrase in self_invalidating
                for phrase in (
                    "already-registered response",
                    "flush-only",
                    "abort-edge",
                )
            )
            or any(
                phrase in self_invalidating
                for phrase in (
                    "guarantee required",
                    "bins are forceable",
                    "dut-controlled stall",
                    "force/identify the required",
                )
            )
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT treats observable temporal "
                "history or coverage controllability as missing architecture. "
                "When both bridge boundaries are declared, distinguish an "
                "already-registered response from a new response on an abort "
                "edge by tracking prior-cycle upstream handshakes and current "
                "downstream response visibility. For required output-side "
                "address/outstanding bins, derive legal upstream inputs from "
                "the frozen mapping and delay driven downstream responses to "
                "create outstanding work. A DUT that then refuses the required "
                "observable scenario produces a coverage failure; Architect "
                "does not guarantee that the implementation will pass its test."
            )
        verifier_process_conflict = conflict_category in {
            "capacity",
            "coverage_contract_conflict",
            "coverage_contract_inconsistency",
            "missing_contract_bindings",
            "missing_executable_contract_artifacts",
            "missing_observation_binding",
            "missing_previous_artifact_for_targeted_correction",
            "process_scope",
            "response_capacity",
            "tooling_contract_gap",
            "verifier_api_gap",
            "verifier_delivery_failure",
        } or any(phrase in self_invalidating for phrase in (
            "response transport budget",
            "response budget",
            "split delivery",
            "split the delivery",
            "deliver in multiple turns",
            "multiple response turns",
            "generation capacity",
            "generation limit",
            "artifact delivery",
            "verifier_tool automatic_reuse",
            "verifier_tool api",
            "callable api contract",
            "missing previous artifact",
        ))
        if any(phrase in self_invalidating for phrase in (
            "statements agree", "these statements agree", "no contradiction exists",
            "no conflict exists", "no conflict actually exists", "no ambiguity exists",
            "no architectural decision", "withdraw escalation",
            "regenerate verification instead of escalating",
            "output capacity", "response capacity", "token limit",
            "cannot be completed within this response",
            "verifier_delivery_failure", "artifacts could not be represented",
            "contract itself is consistent",
        )) or verifier_process_conflict or (
            (decision := str(conflict.get("requested_architect_decision", "")).strip().lower())
            in {"none", "none."} or decision.startswith(("none;", "none,"))
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT invalidates itself by concluding "
                "that the contract agrees, needs no Architect decision, or only "
                "encountered a Verifier-owned response-capacity problem"
            )
        if any(phrase in self_invalidating for phrase in (
            "previous_content", "prior test file content", "prior source",
            "planned_file", "planned file",
        )) and any(
            phrase in self_invalidating
            for phrase in ("truncat", "incomplete", "not available")
        ):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT escalates a defect in the Verifier's "
                "own prior generated output (previous_content reported as truncated "
                "or incomplete), not a frozen-contract question; Architect has no "
                "artifact that fixes this. Emit a fresh, complete replacement for "
                "the affected file(s) instead of escalating."
            )
        if any(phrase in self_invalidating for phrase in (
            "input_evidence_mismatch",
            "patch_context_mismatch",
            "artifact_mismatch",
            "actual current file snapshot",
            "exact current on-disk artifact",
            "precise validator-flagged region",
            "updated findings",
            "patch_validation_error",
        )):
            raise ArtifactValidationError(
                "Verifier ARCHITECTURE_CONFLICT describes a Verifier patch/input/"
                "validator evidence mismatch, not an unresolved frozen hardware "
                "semantic. Architect cannot provide or repair Verifier-owned file "
                "snapshots. Continue from previous_verifier_output and correct only "
                "the remaining deterministic findings."
            )
        if "operation_sampling_bindings" in self_invalidating or "operation sampling bindings" in self_invalidating:
            raise ArtifactValidationError(
                "OPERATION_SAMPLING_BINDINGS is never a frozen architecture artifact "
                "and Architect never supplies it: it is a module-level literal list "
                "that the Verifier itself declares in its own test file content, "
                "binding each operation coverage point already in operation_coverage "
                "to a reusable template or custom observer. A missing or invalid "
                "entry is always a Verifier defect to fix directly, never an "
                "architecture conflict to escalate."
            )
        if any(phrase in self_invalidating for phrase in (
            "operation obligation id",
            "operation-obligation id",
            "operation coverage id namespace",
            "operation-obligation id namespace",
            "authoritative operation-obligation",
            "verifier-defined operation id namespace",
        )):
            raise ArtifactValidationError(
                "Operation coverage obligation IDs are generated by the deterministic "
                "Verifier taxonomy from the frozen operation metadata; they are not "
                "an Architect-owned interface namespace. Copy the exact IDs supplied "
                "in the current operation_coverage/coverage findings and correct the "
                "Verifier files locally instead of escalating an architecture conflict."
            )
        unknown = sorted(set(conflict["affected_modules"]) - module_names)
        if unknown:
            raise ArtifactValidationError(
                f"Verifier conflict references undeclared modules: {unknown}; "
                f"affected_modules must use exact names from module_manifest.modules[].name, "
                f"never a test/reference file name. Declared modules are: {sorted(module_names)}"
            )
        return

    if status != "VERIFICATION_READY":
        raise ArtifactValidationError(f"Unknown verifier status: {status!r}")
    if conflict is not None:
        raise ArtifactValidationError("VERIFICATION_READY cannot also contain architecture_conflict")
    if not references or not tests:
        raise ArtifactValidationError("VERIFICATION_READY requires reference model and cocotb tests")
    z3_assessment_report(result, context)
    extension_errors = validate_verifier_extension_bundles(
        context["frozen_architecture"]["architecture_contract"],
        result.get("feature_extensions", []),
        source_files=[*references, *tests],
        interface=context["frozen_architecture"]["interface_contract"],
        require_runtime_evidence=True,
        review_notes=review_notes,
    )
    if extension_errors:
        from multigent.verifier_tool.orchestration.instrumentation import collect_execution_preflight
        execution_errors = collect_execution_preflight(
            [str(item['content']) for item in tests],
            context['frozen_architecture']['interface_contract'],
        )
        raise ArtifactValidationError(
            "Invalid Verifier feature extensions: " + "; ".join([*extension_errors, *execution_errors])
        )
    try:
        extension_manifest = build_feature_extension_manifest(
            context["frozen_architecture"]["architecture_contract"],
            result.get("feature_extensions", []),
            source_files=[*references, *tests],
            interface=context["frozen_architecture"]["interface_contract"],
        )
        extension_coverage_plan = build_extension_coverage_plan(
            extension_manifest
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise ArtifactValidationError(
            f"Cannot compile required extension coverage: {exc}"
        ) from exc
    if str(plan["top_module"]) != top:
        raise ArtifactValidationError(f"Verification plan top={plan['top_module']!r} does not match manifest top={top!r}")

    reference_names: set[str] = set()
    for item in references:
        name = safe_python_filename(str(item["path"]), owned_root="reference")
        if name in reference_names:
            raise ArtifactValidationError(f"Duplicate reference filename: {name}")
        reference_names.add(name)
        validate_python_content(
            name, str(item["content"]), cocotb_required=False, cocotb_forbidden=True,
            owned_sources=_owned_python_modules(result),
        )

    test_names: set[str] = set()
    test_modules: set[str] = set()
    test_contents: list[str] = []
    authored_test_contents: list[str] = []
    implemented_obligations: set[str] = set()
    minimum_randomized = int(
        context.get("verification_policy", {}).get(
            "randomized_transactions_minimum", 0
        )
    )
    automatic_metadata = build_architect_operation_metadata(
        context["frozen_architecture"]["architecture_contract"],
        context["frozen_architecture"]["interface_contract"],
    )
    automatic_campaign_report = automatic_campaign_support(
        automatic_metadata,
        context["frozen_architecture"]["architecture_contract"],
    )
    # See _with_contract_generated_blocks: obligation bookkeeping stays
    # gated on every operation qualifying (no mixed code-owned/LLM-owned
    # mode yet), but embedding the executable campaign test is safe to
    # relax to "at least one operation qualifies" -- the campaign's own
    # per-operation loop skips whichever operations do not.
    automatic_campaign_supported = bool(automatic_campaign_report["supported"])
    any_operation_campaign_supported = bool(automatic_campaign_report["any_operation_supported"])
    for test_index, item in enumerate(tests):
        name = safe_python_filename(str(item["path"]), owned_root="tests")
        if name in test_names:
            raise ArtifactValidationError(f"Duplicate test filename: {name}")
        test_names.add(name)
        test_modules.add(Path(name).stem)
        if "full" not in set(item["regression_groups"]):
            raise ArtifactValidationError(f"Initial verifier test file {name} must belong to full regression")
        content = str(item["content"])
        try:
            from multigent.verifier_tool.orchestration.failure_reporting import execution_role_bindings
            file_plan = {**build_interface_coverage_plan(
                context["frozen_architecture"]["interface_contract"]),
                "execution_roles": execution_role_bindings(result.get("feature_extensions", []), str(item["path"]))}
            validate_contract_generated_block(
                content,
                file_plan,
                context["frozen_architecture"]["architecture_contract"],
                include_automatic_campaign=(
                    any_operation_campaign_supported and test_index == 0
                ),
                randomized_transactions_minimum=minimum_randomized,
            )
        except (SyntaxError, ValueError) as exc:
            raise ArtifactValidationError(
                f"Generated test file {name} has invalid protocol instrumentation: {exc}"
            ) from exc
        # Strip only AFTER checking the exact tool-owned block. Its private
        # decorators are not authored-code violations, nor permission for
        # authored tests to bypass the public coverage decorator.
        authored_test_contents.append(strip_contract_generated_block(content))
        validate_python_content(name, content, cocotb_required=True, owned_sources=_owned_python_modules(result))
        raw_obligations = list(map(str, item["coverage_obligations"]))
        if len(raw_obligations) != len(set(raw_obligations)):
            raise ArtifactValidationError(
                f"Generated test file {name} coverage_obligations contains duplicates"
            )
        declared_obligations = set(raw_obligations)
        code_obligations = extract_coverage_obligations(name, content)
        if declared_obligations != code_obligations:
            difference = coverage_obligation_mapping_diff(
                declared_obligations, code_obligations
            )
            raise ArtifactValidationError(
                f"Generated test file {name} coverage_obligations must match its "
                "module-level COVERAGE_OBLIGATIONS constant; "
                f"missing_in_source_constant={difference['missing_in_source_constant']}, "
                f"unexpected_in_source_constant={difference['unexpected_in_source_constant']}. "
                "Update only the stale side so both preserve the frozen deterministic plan."
            )
        implemented_obligations.update(declared_obligations)
        test_contents.append(content)

    try:
        operation_plan = operation_plan_for_tests(
            operation_coverage, test_contents,
            context["frozen_architecture"]["architecture_contract"],
            context["frozen_architecture"]["interface_contract"],
        )
    except OperationSamplingError as exc:
        raise ArtifactValidationError(f"Invalid operation sampling bindings: {exc}") from exc
    operation_errors = validate_operation_coverage(
        context["frozen_architecture"]["architecture_contract"],
        effective_operation_coverage(operation_coverage, operation_plan),
    )
    operation_errors.extend(
        validate_frozen_operation_scope(
            context["frozen_architecture"]["architecture_contract"],
            effective_operation_coverage(operation_coverage, operation_plan),
        )
    )
    if operation_errors:
        raise ArtifactValidationError(
            "Invalid operation coverage: " + "; ".join(operation_errors)
        )

    normalize_plan_test_modules(plan)
    normalized_plan_modules = set(map(str, plan["test_modules"]))
    if normalized_plan_modules != test_modules:
        raise ArtifactValidationError(
            "verification_plan.test_modules must reference exactly the generated test files"
        )

    policy = context["verification_policy"]
    minimum_randomized = int(policy.get("randomized_transactions_minimum", 0))
    if policy.get("randomized_stimulus_enabled") is False and int(plan["randomized_test_count"]) != 0:
        raise ArtifactValidationError("Randomized stimulus is disabled: set randomized_test_count=0 and use directed/solver inputs only")
    if int(plan["randomized_test_count"]) < minimum_randomized:
        raise ArtifactValidationError(
            f"Verifier randomized_test_count={plan['randomized_test_count']} is below policy minimum {minimum_randomized}"
        )
    minimum_wall_timeout = int(policy.get("regression_wall_timeout_seconds_minimum", 1))
    if int(plan["timeout_seconds"]) < minimum_wall_timeout:
        raise ArtifactValidationError(
            f"Verifier timeout_seconds={plan['timeout_seconds']} is below full-regression wall-clock policy minimum {minimum_wall_timeout}"
        )
    if set(map(str, plan["regression_groups"]["full"])) != test_modules:
        raise ArtifactValidationError("Initial full regression group must contain every generated test module")

    interface_plan = build_interface_coverage_plan(
        context["frozen_architecture"]["interface_contract"]
    )
    deterministic_plan = merge_coverage_plans(
        interface_plan,
        operation_plan,
        extension_coverage_plan,
    )
    required_obligations = {
        str(item["id"]) for item in deterministic_plan["obligations"]
    }
    # Lifecycle/protocol/operation obligations that the automatic campaign
    # actually drives are deliberately not assigned to LLM-authored
    # COVERAGE_OBLIGATIONS bookkeeping -- per operation and, for a shared
    # protocol channel, only when every operation on it qualifies (see
    # code_owned_obligations_for_supported_operations's docstring for why
    # a wrong attribution here fails loudly at simulation time rather
    # than silently under-covering).
    supported_operation_names = {
        name
        for name, info in automatic_campaign_report["operations"].items()
        if info.get("known_scope_campaign_supported", info["supported"])
    }
    # Wider than supported_operation_names: an operation blocked only on
    # arithmetic still gets real protocol/lifecycle traffic from
    # _run_arithmetic_blocked_operation_smoke, so its own channel/
    # command/status obligations close the same way a fully-supported
    # operation's do (see code_owned_obligations_for_supported_operations's
    # docstring). scope=="operation" obligations stay gated on the
    # narrower set regardless -- only this widens.
    protocol_lifecycle_ready_names = {
        name
        for name, info in automatic_campaign_report["operations"].items()
        if info["protocol_lifecycle_supported"]
    }
    reset_signal = next(
        (
            str(item.get("name", ""))
            for item in context["frozen_architecture"]["interface_contract"].get("signals", [])
            if isinstance(item, dict) and item.get("role") == "reset"
        ),
        None,
    )
    code_owned_runtime_obligations = code_owned_obligations_for_supported_operations(
        deterministic_plan["obligations"],
        automatic_metadata,
        supported_operation_names,
        reset_signal_name=reset_signal,
        protocol_lifecycle_ready_operations=protocol_lifecycle_ready_names,
    )
    operation_names = [
        str(item["operation_name"]) for item in operation_coverage
    ]
    implemented_obligations = {
        canonicalize_operation_obligation_claim(item, operation_names)
        for item in implemented_obligations
    }
    implemented_obligations.update(code_owned_runtime_obligations)
    missing_obligations = sorted(required_obligations - implemented_obligations)
    unknown_obligations = sorted(implemented_obligations - required_obligations)
    if missing_obligations or unknown_obligations:
        raise ArtifactValidationError(
            "Verifier coverage-obligation mapping does not match the deterministic "
            f"plan; missing={missing_obligations}, unknown={unknown_obligations}. "
            "The test artifact coverage_obligations list and its matching "
            "module-level COVERAGE_OBLIGATIONS constant are already required to "
            "be identical: add every missing ID to both and remove every unknown "
            "ID from both. Reconcile STIMULUS_COVERAGE_INTENTS and matching "
            "STIMULUS record targets at the same time; preserve still-required "
            "targets and semantic checks, relabeling checks only to applicable "
            "IDs. Do not alter the frozen deterministic plan."
        )

    if not automatic_campaign_supported:
        try:
            validate_verifier_authored_structure(
                test_contents,
                required_obligations,
                context["frozen_architecture"]["architecture_contract"],
                context["frozen_architecture"]["interface_contract"],
                randomized_transactions_minimum=minimum_randomized,
                code_owned_obligations=code_owned_runtime_obligations,
                support_sources=[
                    str(item["content"])
                    for item in result.get("reference_files", [])
                ],
                review_notes=review_notes,
            )
        except (SyntaxError, ValueError) as exc:
            raise ArtifactValidationError(
                f"Verifier TB review structure is invalid: {exc}"
            ) from exc

    # Ready/valid correctness is temporal, not a property of Python loop
    # nesting or variable spelling. The generated TB assertion checks the
    # actual sampled valid/payload history during simulation instead.
    support_contents = [str(item["content"]) for item in references]
    from multigent.verifier_tool.components import validate_local_component_sources, ComponentExtensionError
    try:
        validate_local_component_sources({str(item['path']): str(item['content'])
            for item in [*references, *tests]})
    except ComponentExtensionError as exc:
        raise ArtifactValidationError(f'Invalid local component wiring: {exc}') from exc
    validate_cocotb_phase_safety([*test_contents, *support_contents])
    validate_runtime_coverage_instrumentation(
        authored_test_contents, context,
        automatic_carrier_indices={0} if any_operation_campaign_supported else set(),
    )
    validate_generated_accessor_bindings([*authored_test_contents, *support_contents], context)
    if not automatic_campaign_supported:
        validate_required_signal_coverage([*test_contents, *support_contents], context)
        validate_operation_coverage_sampling(
            test_contents, operation_coverage,
        )
