"""Tool-owned Architect arithmetic schema, reference checks, and compilation.

Architect declares semantics; this module resolves named types/objects without
guessing activation, accumulator type, conversion points, or stage order.
"""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator

from multigent.verifier_tool.operation._shared.attention_profiles import (
    PROFILES as ATTENTION_PROFILES,
    profile_module as attention_profile,
)
from multigent.verifier_tool.operation.contract_types import (
    ArithmeticMetadataError as ArithmeticMetadataError,
    _dtype as _dtype,
    _named as _named,
    _type_bounds as _type_bounds,
)

from .formula import FormulaError, compile_formula
from .io_metadata import declared_serialization, serialization_schema


OPERATION_ARITHMETIC_SCHEMA_PATH = Path(__file__).with_name("arithmetic_metadata.schema.json")


@lru_cache(maxsize=1)
def _schema() -> dict[str, Any]:
    schema = json.loads(OPERATION_ARITHMETIC_SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


def operation_arithmetic_schema() -> dict[str, Any]:
    """Return a provider-compatible inline schema fragment, owned by the tool."""

    return {key: deepcopy(value) for key, value in _schema().items() if key != "$schema"}


def with_operation_arithmetic_schema(
    schema: Mapping[str, Any], *, required: bool = True,
) -> dict[str, Any]:
    """Compose tool-owned arithmetic and object serialization fields."""
    result = deepcopy(dict(schema))
    try:
        operation = result["properties"]["architecture_contract"]["properties"]["operations"]["items"]
        operation["properties"]["arithmetic"] = operation_arithmetic_schema()
        objects = result["properties"]["architecture_contract"]["properties"]["data_objects"]["items"]
        objects["properties"]["serialization"] = serialization_schema()
        object_fields = list(objects.get("required", []))
        if required and "serialization" not in object_fields:
            object_fields.append("serialization")
        objects["required"] = object_fields if required else [name for name in object_fields if name != "serialization"]
    except (KeyError, TypeError) as exc:
        raise ArithmeticMetadataError("Architect schema needs architecture_contract operations and data_objects items") from exc
    fields = list(operation.get("required", []))
    if required and "arithmetic" not in fields:
        fields.append("arithmetic")
    operation["required"] = fields if required else [name for name in fields if name != "arithmetic"]
    return result


def compile_operation_arithmetic(
    operation: Mapping[str, Any], architecture: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and resolve the compact declaration into canonical arithmetic."""

    if "arithmetic" not in operation:
        raise ArithmeticMetadataError(
            "arithmetic is required: Architect must declare numeric rules explicitly, "
            "or select llm_extension with exact semantics; no inference or default is allowed"
        )
    declaration = operation["arithmetic"]
    errors = list(Draft202012Validator(_schema()).iter_errors(declaration))
    if errors:
        # Select the matching profile's errors to avoid an unhelpful anyOf dump.
        profile = declaration.get("classifier_profile") if isinstance(declaration, Mapping) else None
        branch = next((item for item in _schema()["anyOf"]
                       if profile in item["properties"]["classifier_profile"]["enum"]), None)
        if branch is not None:
            errors = list(Draft202012Validator(branch).iter_errors(declaration))
        details = "; ".join(
            f"{'.'.join(map(str, error.absolute_path)) or 'arithmetic'}: {error.message}"
            for error in errors[:3]
        )
        raise ArithmeticMetadataError(details)
    assert isinstance(declaration, Mapping)
    from .structured import STRUCTURED_PROFILES, compile_structured_arithmetic
    if declaration["classifier_profile"] in STRUCTURED_PROFILES:
        return compile_structured_arithmetic(operation, architecture, declaration)
    if declaration["classifier_profile"] == "llm_extension":
        if not str(operation.get("semantics", "")).strip():
            raise ArithmeticMetadataError("llm_extension requires explicit operations[].semantics")
        return {
            **deepcopy(dict(declaration)),
            "semantics": operation["semantics"],
            "accumulator_data_type": None, "reduction_dimensions": [], "post_operations": [],
            "metadata_origin": "explicit_contract", "support_status": "llm_extension_required",
        }
    profile = declaration["classifier_profile"]
    if profile in ATTENTION_PROFILES:
        return attention_profile(profile, "contract").compile_contract(operation, architecture, declaration)
    from ...operation.components.matmul.contract import compile_contract

    return compile_contract(operation, architecture, declaration)


def validate_resolved_arithmetic(metadata: Mapping[str, Any]) -> None:
    """Apply the same checks to externally supplied canonical metadata.

    Full verification_metadata must not bypass the compact declaration contract.
    This checks references and supported numeric rules, without filling any gaps.
    """
    arithmetic = metadata.get("arithmetic", {})
    profile = arithmetic.get("classifier_profile")
    from .structured import STRUCTURED_PROFILES, validate_structured_resolved
    if profile in STRUCTURED_PROFILES:
        validate_structured_resolved(metadata)
        return
    if profile == "llm_extension":
        for field in ("reason", "semantics"):
            if not isinstance(arithmetic.get(field), str) or not arithmetic[field].strip():
                raise ArithmeticMetadataError(f"llm_extension requires explicit {field}")
        return
    if profile in ATTENTION_PROFILES:
        branch = next(
            item for item in _schema()["anyOf"]
            if profile in item["properties"]["classifier_profile"]["enum"]
        )
        attention_profile(profile, "contract").validate_resolved(metadata, branch["required"])
        return
    if profile != "integer_matrix_multiply":
        raise ArithmeticMetadataError(f"Unknown classifier_profile={profile!r}; declare llm_extension explicitly")
    from ...operation.components.matmul.contract import validate_resolved

    validate_resolved(metadata, _schema()["anyOf"][0]["required"])


def validate_architecture_operation_arithmetic(
    architecture: Mapping[str, Any], *, require_arithmetic: bool = True,
    previous_architecture: Mapping[str, Any] | None = None,
) -> list[str]:
    """Validate initial declarations and forbid erasing them during revisions."""

    previous = {str(item.get("name", "")) for item in (previous_architecture or {}).get("operations", [])
                if isinstance(item, Mapping) and "arithmetic" in item}
    errors: list[str] = []
    dimension_extents = {
        str(item["name"]): int(item["minimum"])
        for item in architecture.get("dimensions", [])
        if isinstance(item, Mapping) and item.get("minimum") == item.get("maximum")
    }
    data_type_widths = {
        str(item["name"]): int(item["width_bits"])
        for item in architecture.get("data_types", [])
        if isinstance(item, Mapping)
    }
    for obj in architecture.get("data_objects", []):
        try:
            declared_serialization(
                obj,
                dimension_extents=dimension_extents,
                element_width_bits=data_type_widths.get(str(obj.get("data_type", ""))),
            )
        except ValueError as exc:
            errors.append(str(exc))
    for operation in architecture.get("operations", []):
        if not isinstance(operation, Mapping):
            continue
        name = str(operation.get("name", ""))
        if "arithmetic" not in operation:
            if require_arithmetic or name in previous:
                errors.append(f"operation {name!r}.arithmetic is required; explicit semantics cannot fall back to legacy inference")
            continue
        try:
            compile_operation_arithmetic(operation, architecture)
        except ArithmeticMetadataError as exc:
            errors.append(f"operation {name!r}.arithmetic: {exc}")
    return errors


def operation_formula_compilation_report(
    architecture: Mapping[str, Any],
) -> dict[str, Any]:
    """Report the Contract Reviewer's solver decision for every operation.

    Coverage goals are intentionally absent: the Architect declares operation
    semantics, while the Verifier owns bins and predicates after the formula
    has crossed this compilation gate.
    """

    entries: list[dict[str, Any]] = []
    for operation in architecture.get("operations", []):
        if not isinstance(operation, Mapping):
            continue
        operation_name = str(operation.get("name", ""))
        declaration = operation.get("arithmetic")
        if not isinstance(declaration, Mapping):
            entries.append(
                {
                    "operation": operation_name,
                    "status": "missing_arithmetic",
                    "stages": [],
                }
            )
            continue
        if declaration.get("classifier_profile") == "llm_extension":
            entries.append(
                {
                    "operation": operation_name,
                    "status": "architect_declared_llm_extension",
                    "reason": str(declaration.get("reason", "")),
                    "extension_request": declaration.get("extension_request"),
                    "stages": [],
                }
            )
            continue
        stages: list[dict[str, Any]] = []
        failed = False
        post_operations = declaration.get("post_operations", {})
        if isinstance(post_operations, Mapping):
            for stage_name, stage in post_operations.items():
                if not isinstance(stage, Mapping) or stage.get("kind") != "llm_defined":
                    continue
                formula = str(stage.get("formula", ""))
                try:
                    compiled = compile_formula(formula)
                except FormulaError as exc:
                    failed = True
                    stages.append(
                        {
                            "stage": str(stage_name),
                            "status": "solver_compile_failed",
                            "formula": formula,
                            "diagnostic": str(exc),
                        }
                    )
                else:
                    stages.append(
                        {
                            "stage": str(stage_name),
                            "status": "solver_compiled",
                            "formula": formula,
                            "solver_ir": str(compiled.expression),
                            "domain_constraints": [
                                str(item) for item in compiled.constraints
                            ],
                        }
                    )
        entries.append(
            {
                "operation": operation_name,
                "status": "solver_compile_failed" if failed else "solver_ready",
                "stages": stages,
            }
        )
    return {
        "schema_version": 1,
        "owner": "contract_reviewer",
        "coverage_owner": "verifier",
        "status": (
            "BLOCKED"
            if any(item["status"] in {"missing_arithmetic", "solver_compile_failed"} for item in entries)
            else "PASS"
        ),
        "operations": entries,
    }


__all__ = [
    "OPERATION_ARITHMETIC_SCHEMA_PATH", "ArithmeticMetadataError", "_dtype", "_named", "_type_bounds",
    "compile_operation_arithmetic", "operation_arithmetic_schema",
    "operation_formula_compilation_report",
    "validate_architecture_operation_arithmetic", "with_operation_arithmetic_schema",
]
