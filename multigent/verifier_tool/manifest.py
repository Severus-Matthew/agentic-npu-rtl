"""Frozen verification manifests for runtime coverage and review."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping


TAXONOMY_VERSION = "accelerator_verification_v2.15"
QUALIFICATION_CATALOG_VERSION = "v2.15"


_PREDICATES: dict[tuple[str, str], str] = {
    ("reset_behavior", "asserted"): "sample(reset)==active_value",
    ("reset_behavior", "deasserted"): "sample(reset)!=active_value",
    ("reset_behavior", "release"): "previous(reset)==active_value and sample(reset)!=active_value",
    ("completion_behavior", "observed"): "rising_edge(completion) after accepted_legal_job",
    ("completion_behavior", "back_to_back"): "count(rising_edge(completion))>=2",
    ("error_behavior", "inactive"): "sample(error)==0 during legal_work",
    ("error_behavior", "asserted"): "sample(error)==1 after contracted_illegal_input",
    ("error_behavior", "recovered"): "previous(error)==1 and sample(error)==0",
}


def _json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def manifest_hash(value: Mapping[str, Any]) -> str:
    """Return a stable SHA-256 identity for a JSON-compatible manifest."""

    return hashlib.sha256(_json(value)).hexdigest()


def _declarative_bin_predicate(item: Mapping[str, Any]) -> dict[str, Any] | None:
    values = item.get("values")
    if isinstance(values, Mapping):
        return {"kind": "sample_values", "values": dict(values)}
    if isinstance(item.get("event"), str):
        return {"kind": "observed_event", "event": str(item["event"])}
    interval = item.get("range")
    if isinstance(interval, list) and len(interval) == 2:
        return {"kind": "inclusive_range", "low": interval[0], "high": interval[1]}
    return None


def compile_verification_manifest(
    interface_plan: Mapping[str, Any],
    operation_plan: Mapping[str, Any],
    lifecycle_plan: Mapping[str, Any] | None = None,
    extension_plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile immutable obligations and support dispositions before simulation."""

    has_extension_coverage = bool((extension_plan or {}).get("obligations"))
    obligations: list[dict[str, Any]] = []
    unresolved: list[str] = []
    for obligation in [
        *interface_plan.get("obligations", []),
        *operation_plan.get("obligations", []),
        *(lifecycle_plan or {}).get("obligations", []),
        *(extension_plan or {}).get("obligations", []),
    ]:
        obligation_id = str(obligation["id"])
        bins: list[dict[str, Any]] = []
        for raw_bin in obligation.get("bins", []):
            item = dict(raw_bin)
            required = bool(item.get("required", True))
            applicability = dict(
                item.get(
                    "applicability",
                    {
                        "status": (
                            "required_reachable" if required else "diagnostic_only"
                        ),
                        "basis": "resolved coverage plan",
                    },
                )
            )
            status = str(applicability.get("status", "metadata_missing"))
            if status in {
                "metadata_missing",
                "generation_inconclusive",
                "unsupported_known_feature",
                "llm_extension_required",
            }:
                unresolved.append(f"{obligation_id}.{item.get('name')}:{status}")
            predicate = item.get("predicate") or _declarative_bin_predicate(item) or {
                "kind": "registered_runtime_predicate",
                "expression": _PREDICATES.get(
                    (str(obligation.get("template", "")), str(item.get("name", ""))),
                    f"{obligation.get('template')}.{item.get('name')}",
                ),
            }
            bins.append(
                {
                    "id": f"{obligation_id}.{item['name']}",
                    "required": required and status == "required_reachable",
                    "minimum_hits": int(item.get("minimum_hits", 1)),
                    "predicate": predicate,
                    "applicability": applicability,
                }
            )
        category = str(obligation.get("category", ""))
        if not category:
            category = (
                "operation"
                if obligation.get("template") == "operation_coverpoint"
                else "lifecycle"
                if obligation.get("template")
                in {
                    "reset_behavior",
                    "busy_behavior",
                    "completion_behavior",
                    "error_behavior",
                    "command_legality",
                    "job_lifecycle",
                    "reset_abort_phase",
                    "post_reset_purity",
                }
                else "protocol"
            )
        obligations.append(
            {
                "id": obligation_id,
                "category": category,
                "sample_unit": str(
                    obligation.get(
                        "sample_unit",
                        "checked_job" if obligation.get("template") == "operation_coverpoint" else obligation.get("scope", "event"),
                    )
                ),
                "controllability": str(
                    obligation.get("controllability", "resolved_from_endpoint_roles")
                ),
                "bins": bins,
            }
        )
    operation_support = []
    for operation in operation_plan.get("operation_metadata", {}).get("operations", []):
        arithmetic = operation.get("arithmetic", {})
        dimensions = dict(operation.get("dimensions", {}))

        def object_summary(binding: Mapping[str, Any]) -> dict[str, Any]:
            axes = list(map(str, binding.get("dimensions", [])))
            extents = [dimensions.get(axis) for axis in axes]
            expected_elements = (
                math.prod(map(int, extents))
                if extents and all(isinstance(value, int) and value >= 0 for value in extents)
                else None
            )
            return {
                "data_object": str(binding.get("data_object", "")),
                "object_role": str(binding.get("object_role", "")),
                "channel": str(binding.get("channel", "")),
                "dimensions": axes,
                "expected_logical_elements": expected_elements,
                "data_type": dict(binding.get("data_type", {})),
                "signals": dict(binding.get("signals", {})),
                "serialization": dict(binding.get("serialization", {})),
            }

        operation_support.append(
            {
                "operation_name": str(operation.get("operation_name", "")),
                "family": str(operation.get("family", "")),
                "classifier_profile": str(arithmetic.get("classifier_profile", "")),
                "support_status": str(
                    arithmetic.get(
                        "support_status",
                        "llm_extension_required"
                        if arithmetic.get("classifier_profile") == "llm_extension"
                        else "metadata_missing",
                    )
                ),
                "dimensions": dimensions,
                "stage_order": list(arithmetic.get("stage_order", [])),
                "arithmetic": dict(arithmetic),
                "inputs": [
                    object_summary(item)
                    for item in operation.get("inputs", [])
                    if isinstance(item, Mapping)
                ],
                "outputs": [
                    object_summary(item)
                    for item in operation.get("outputs", [])
                    if isinstance(item, Mapping)
                ],
                "lifecycle": dict(operation.get("lifecycle", {})),
            }
        )
    result = {
        "schema_version": 2,
        "taxonomy_version": TAXONOMY_VERSION,
        "qualification_catalog_version": QUALIFICATION_CATALOG_VERSION,
        "identity_inputs": [
            "contract_hash",
            "resolved_parameter_hash",
            "dut_revision_hash",
            "tool_version_hash",
            "classifier_version_hash",
        ],
        "protocol_groups": list(
            interface_plan.get("standard_protocol_plan", {}).get("groups", [])
        ),
        "operation_support": operation_support,
        "obligations": obligations,
        "unresolved_obligations": sorted(unresolved),
        "closure": {
            "freeze_before_execution": True,
            "require_all_applicable_checkers_active": True,
            "require_complete_transaction_ledgers": True,
            "require_no_unresolved_obligations": True,
            "diagnostic_bins_in_denominator": False,
            "extension_semantics_reported_separately": not has_extension_coverage,
            "extension_bins_share_required_denominator": has_extension_coverage,
        },
    }
    result["manifest_hash"] = manifest_hash(result)
    return result


__all__ = ["QUALIFICATION_CATALOG_VERSION", "TAXONOMY_VERSION",
           "compile_verification_manifest", "manifest_hash"]
