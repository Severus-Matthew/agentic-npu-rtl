"""Normalized Architect-request/Verifier-implementation extension boundary.

This package deliberately stops before qualification or promotion.  A bundle is
Verifier-owned evidence describing one contract-local implementation; it is not a
new pool entry and never mutates verifier_tool source at runtime.
"""

from __future__ import annotations

import ast
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml
from jsonschema import Draft202012Validator

from .assertion_evidence import checks as _positive_assertion_checks
from .assertion_evidence import Flow, required_bin, positive_witness, required_decision, required_field, guarded_result_bins


ROOT = Path(__file__).parent
REQUEST_SCHEMA_PATH = ROOT / "extension_request.schema.json"
BUNDLE_SCHEMA_PATH = ROOT / "extension_bundle.schema.json"
EXAMPLES_PATH = ROOT / "examples.yaml"


class FeatureExtensionError(ValueError):
    """An extension request or Verifier-authored bundle is not auditable."""


@lru_cache(maxsize=2)
def _load_schema(path: Path) -> dict[str, Any]:
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


def extension_request_schema() -> dict[str, Any]:
    return deepcopy(_load_schema(REQUEST_SCHEMA_PATH))


def extension_bundle_schema() -> dict[str, Any]:
    return deepcopy(_load_schema(BUNDLE_SCHEMA_PATH))


def with_architect_extension_request_schema(
    schema: Mapping[str, Any], *, required: bool = False,
) -> dict[str, Any]:
    """Add contract-level extension requests without copying them into base schema."""

    result = deepcopy(dict(schema))
    try:
        architecture = result["properties"]["architecture_contract"]
        properties = architecture["properties"]
    except (KeyError, TypeError) as exc:
        raise FeatureExtensionError(
            "Architect schema needs architecture_contract.properties"
        ) from exc
    properties["verification_extensions"] = {
        "type": "array",
        "items": extension_request_schema(),
        "description": (
            "Only contract-required behavior absent from the closed verifier_tool pools. "
            "Architect declares meaning and target; Verifier owns implementation."
        ),
    }
    from multigent.verifier_tool.pool.tag_pool import verification_vocabulary_schema

    properties["verification_vocabulary"] = {
        **verification_vocabulary_schema(),
        "description": (
            "Contract-local roles, semantic classes, and verification tags that are "
            "absent from the closed pools. Definitions remain local and are never promoted."
        ),
    }
    fields = list(architecture.get("required", []))
    if required and "verification_extensions" not in fields:
        fields.append("verification_extensions")
    architecture["required"] = fields
    return result


def with_verifier_extension_bundle_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Add an OpenAI-strict transport for contract-local Verifier bundles.

    Canonical bundles intentionally contain free-form JSON mappings for bindings,
    parameters, and predicates. OpenAI strict structured outputs reject dynamic
    object keys, so only the API boundary serializes those mappings as JSON
    strings. :func:`decode_verifier_extension_transport` restores the canonical
    bundle before any persistence or semantic validation. The internal bundle
    schema and every saved artifact therefore remain unchanged.
    """

    result = deepcopy(dict(schema))
    try:
        properties = result["properties"]
    except (KeyError, TypeError) as exc:
        raise FeatureExtensionError("Verifier schema needs root properties") from exc
    implementation = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", "name", "file", "symbol"],
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["verifier_python", "protocol_driver"],
            },
            "name": {"type": "string", "minLength": 1},
            "file": {
                "type": ["string", "null"],
                "pattern": "^(reference|tests)/[^/]+\\.py$",
                "description": (
                    "Exact path of a Python file also emitted in test_files or "
                    "reference_model_files. Only one-level reference/*.py or "
                    "tests/*.py paths are valid; never use verification/*.py."
                ),
            },
            "symbol": {
                "type": ["string", "null"],
                "description": "Generated module-level symbol, or null when not applicable.",
            },
        },
    }
    branch_properties = {
        "implementation": implementation,
        "parameters": {
            "type": "string",
            "description": "A JSON-encoded object of branch parameters; use '{}' when empty.",
        },
    }
    branch_required = ["implementation", "parameters"]
    assertion_properties = deepcopy(branch_properties)
    assertion_properties["implementation"]["properties"]["kind"]["enum"] = [
        "verifier_python"
    ]
    coverage_properties = deepcopy(assertion_properties)
    stimulus_properties = deepcopy(branch_properties)
    stimulus_properties["implementation"]["properties"]["kind"]["enum"] = [
        "verifier_python", "protocol_driver"
    ]
    properties["feature_extensions"] = {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "schema_version", "request_id", "id", "domain", "feature_name",
                "target", "description", "bindings", "reuse", "assertion",
                "coverage", "stimulus",
            ],
            "properties": {
                "schema_version": {"type": "integer", "const": 1},
                "request_id": {"type": "string", "minLength": 1},
                "id": {"type": "string", "minLength": 1},
                "domain": {
                    "type": "string",
                    "enum": ["protocol", "lifecycle", "operation"],
                },
                "feature_name": {"type": "string", "minLength": 1},
                "target": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["scope", "name"],
                    "properties": {
                        "scope": {"type": "string", "minLength": 1},
                        "name": {"type": "string", "minLength": 1},
                    },
                },
                "description": {"type": "string", "minLength": 1},
                "bindings": {
                    "type": "string",
                    "description": (
                        "A JSON-encoded non-empty object mapping every Architect-required "
                        "observation name to its concrete binding."
                    ),
                },
                "reuse": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["based_on_features", "helpers"],
                    "properties": {
                        "based_on_features": {
                            "type": "array", "items": {"type": "string"},
                        },
                        "helpers": {
                            "type": "array", "items": {"type": "string"},
                        },
                    },
                },
                "assertion": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": branch_required,
                    "properties": assertion_properties,
                },
                "coverage": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [*branch_required, "bins"],
                    "properties": {
                        **coverage_properties,
                        "bins": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["name", "intent", "predicate"],
                                "properties": {
                                    "name": {"type": "string", "minLength": 1},
                                    "intent": {"type": "string", "minLength": 1},
                                    "predicate": {
                                        "type": "string",
                                        "description": "A JSON-encoded non-empty predicate object.",
                                    },
                                },
                            },
                        },
                    },
                },
                "stimulus": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [*branch_required, "scenarios"],
                    "properties": {
                        **stimulus_properties,
                        "scenarios": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["name", "intent", "parameters"],
                                "properties": {
                                    "name": {"type": "string", "minLength": 1},
                                    "intent": {"type": "string", "minLength": 1},
                                    "parameters": {
                                        "type": "string",
                                        "description": "A JSON-encoded scenario parameter object.",
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
        "description": (
            "Verifier-authored, contract-local implementations for Architect extension "
            "requests. Dynamic mappings use JSON strings only in this API transport; "
            "the runtime decodes them before validation and persistence."
        ),
    }
    required = list(result.get("required", []))
    if "feature_extensions" not in required:
        required.append("feature_extensions")
    result["required"] = required
    return result


def _decode_json_object(value: object, *, location: str, nonempty: bool = False) -> dict[str, Any]:
    if isinstance(value, Mapping):
        decoded = dict(value)
    elif isinstance(value, str):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError as exc:
            raise FeatureExtensionError(
                f"{location} must be a JSON-encoded object: {exc.msg}"
            ) from exc
        if not isinstance(decoded, dict):
            raise FeatureExtensionError(f"{location} must decode to an object")
    else:
        raise FeatureExtensionError(f"{location} must be an object or JSON-object string")
    if nonempty and not decoded:
        raise FeatureExtensionError(f"{location} must not be empty")
    return decoded


def decode_verifier_extension_transport(result: Mapping[str, Any]) -> dict[str, Any]:
    """Decode strict-API bundle strings into the canonical internal shape.

    The operation is idempotent so locally authored canonical results and review
    drafts can pass through the same Verifier code path safely.
    """

    decoded_result = deepcopy(dict(result))
    bundles = decoded_result.get("feature_extensions", [])
    if not isinstance(bundles, list):
        raise FeatureExtensionError("feature_extensions must be a list")
    for bundle_index, bundle in enumerate(bundles):
        if not isinstance(bundle, dict):
            raise FeatureExtensionError(
                f"feature_extensions[{bundle_index}] must be an object"
            )
        prefix = f"feature_extensions[{bundle_index}]"
        bundle["bindings"] = _decode_json_object(
            bundle.get("bindings"), location=f"{prefix}.bindings", nonempty=True
        )
        for branch_name in ("assertion", "coverage", "stimulus"):
            branch = bundle.get(branch_name)
            if not isinstance(branch, dict):
                raise FeatureExtensionError(f"{prefix}.{branch_name} must be an object")
            branch["parameters"] = _decode_json_object(
                branch.get("parameters"),
                location=f"{prefix}.{branch_name}.parameters",
            )
            implementation_spec = branch.get("implementation")
            if isinstance(implementation_spec, dict):
                for optional in ("file", "symbol"):
                    if implementation_spec.get(optional) is None:
                        implementation_spec.pop(optional, None)
        coverage = bundle.get("coverage", {})
        for bin_index, item in enumerate(coverage.get("bins", [])):
            if isinstance(item, dict):
                item["predicate"] = _decode_json_object(
                    item.get("predicate"),
                    location=f"{prefix}.coverage.bins[{bin_index}].predicate",
                    nonempty=True,
                )
        stimulus = bundle.get("stimulus", {})
        for scenario_index, item in enumerate(stimulus.get("scenarios", [])):
            if isinstance(item, dict):
                item["parameters"] = _decode_json_object(
                    item.get("parameters"),
                    location=f"{prefix}.stimulus.scenarios[{scenario_index}].parameters",
                )
    return decoded_result


def _errors(value: object, schema: Mapping[str, Any], location: str) -> list[str]:
    return [
        f"{location}{'.' if error.absolute_path else ''}"
        f"{'.'.join(map(str, error.absolute_path))}: {error.message}"
        for error in sorted(
            Draft202012Validator(schema).iter_errors(value),
            key=lambda item: tuple(map(str, item.absolute_path)),
        )
    ]


def extension_requests(architecture: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = architecture.get("verification_extensions", [])
    if not isinstance(raw, list):
        raise FeatureExtensionError("architecture_contract.verification_extensions must be a list")
    errors: list[str] = []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        errors.extend(_errors(item, _load_schema(REQUEST_SCHEMA_PATH), f"verification_extensions[{index}]"))
        if isinstance(item, Mapping):
            identity = str(item.get("id", ""))
            if identity in seen:
                errors.append(f"verification_extensions[{index}].id duplicates {identity!r}")
            seen.add(identity)
            result.append(deepcopy(dict(item)))
    if errors:
        raise FeatureExtensionError("; ".join(errors))
    return result


def interface_vocabulary_extensions(
    architecture: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return contract-local role/class definitions without mutating either pool."""

    from multigent.verifier_tool.pool.tag_pool import contract_vocabulary_extensions

    roles, semantic_classes, _ = contract_vocabulary_extensions(architecture)
    return roles, semantic_classes


def validate_architect_extension_requests(
    architecture: Mapping[str, Any], interface: Mapping[str, Any],
) -> list[str]:
    """Validate request targets against exact frozen names, never prose/name guesses."""

    try:
        requests = extension_requests(architecture)
    except FeatureExtensionError as exc:
        return [str(exc)]
    # Standard-protocol groups are often carried in the canonical metadata
    # strings accepted by the Architect schema and materialized only by the
    # protocol compiler.  Extension targets must see that same resolved view;
    # looking only for a literal channel["protocol_group"] rejects valid AXI
    # contracts whose group is declared as ``protocol_group=...`` metadata.
    from multigent.verifier_tool.pool.role_pool.standard_protocols import (
        compile_standard_protocol_plan,
        declared_protocol_group,
    )

    compiled_protocol_groups = {
        str(item.get("name", ""))
        for item in compile_standard_protocol_plan(
            interface, require_complete=False
        ).get("groups", [])
        if isinstance(item, Mapping)
    }
    declared_protocol_groups: set[str] = set()
    group_errors: list[str] = []
    for channel in interface.get("channels", []):
        if not isinstance(channel, Mapping):
            continue
        try:
            group = declared_protocol_group(channel)
        except ValueError as exc:
            group_errors.append(str(exc))
            continue
        if group:
            declared_protocol_groups.add(group)
    names = {
        "operation": {str(item.get("name", "")) for item in architecture.get("operations", []) if isinstance(item, Mapping)},
        "data_object": {str(item.get("name", "")) for item in architecture.get("data_objects", []) if isinstance(item, Mapping)},
        "channel": {str(item.get("name", "")) for item in interface.get("channels", []) if isinstance(item, Mapping)},
        "signal": {str(item.get("name", "")) for item in interface.get("signals", []) if isinstance(item, Mapping)},
        "protocol_group": compiled_protocol_groups | declared_protocol_groups,
    }
    from multigent.verifier_tool.pool.tag_pool import validate_contract_vocabulary

    errors: list[str] = validate_contract_vocabulary(architecture, interface)
    errors.extend(group_errors)
    from multigent.verifier_tool.pool.role_pool.interface_semantics import (
        load_interface_semantic_taxonomy,
    )
    from multigent.verifier_tool.pool.role_pool.signal_roles import (
        load_signal_role_taxonomy,
    )

    known_roles = set(load_signal_role_taxonomy()["roles"])
    known_classes = set(load_interface_semantic_taxonomy()["semantic_classes"])
    vocabulary_names: set[tuple[str, str]] = set()
    requests_by_id = {str(item["id"]): item for item in requests}
    for request in requests:
        target = request["target"]
        scope, name = str(target["scope"]), str(target["name"])
        if scope != "interface" and name not in names.get(scope, set()):
            errors.append(
                f"verification extension {request['id']!r} targets unknown {scope} {name!r}"
            )
        if scope == "interface" and name not in {"interface", str(architecture.get("design", {}).get("name", ""))}:
            errors.append(
                f"verification extension {request['id']!r} interface target must be 'interface' or the design name"
            )
        vocabulary = request.get("contract_vocabulary")
        if not isinstance(vocabulary, Mapping):
            continue
        pool = str(vocabulary.get("pool", ""))
        vocabulary_name = str(vocabulary.get("name", ""))
        definition = vocabulary.get("definition", {})
        identity = (pool, vocabulary_name)
        if identity in vocabulary_names:
            errors.append(
                f"verification extension vocabulary duplicates {pool} {vocabulary_name!r}"
            )
        vocabulary_names.add(identity)
        if request.get("domain") != "protocol":
            errors.append(
                f"contract vocabulary extension {request['id']!r} must belong to protocol domain"
            )
        if scope not in {"interface", "signal"}:
            errors.append(
                f"contract vocabulary extension {request['id']!r} must target interface or signal"
            )
        if pool == "signal_role":
            required = {
                "category", "channel_binding", "direction_relation",
                "allowed_directions", "semantic_class_binding",
            }
            missing = sorted(required - set(definition))
            if missing:
                errors.append(
                    f"signal role extension {vocabulary_name!r} definition missing {missing}"
                )
            for field in (
                "category", "channel_binding", "direction_relation",
                "semantic_class_binding",
            ):
                if not definition.get(field):
                    errors.append(
                        f"signal role extension {vocabulary_name!r} needs non-null {field}"
                    )
            if not definition.get("allowed_directions"):
                errors.append(
                    f"signal role extension {vocabulary_name!r} needs allowed_directions"
                )
            if (
                definition.get("channel_binding") == "forbidden"
                and definition.get("direction_relation") != "fixed"
            ):
                errors.append(
                    f"signal role extension {vocabulary_name!r} without a channel "
                    "must use fixed direction_relation"
                )
            if vocabulary_name in known_roles:
                errors.append(
                    f"signal role {vocabulary_name!r} is already built in; use the pool entry"
                )
        elif pool == "semantic_class":
            if not definition.get("allowed_roles"):
                errors.append(
                    f"semantic class extension {vocabulary_name!r} needs allowed_roles"
                )
            if vocabulary_name in known_classes:
                errors.append(
                    f"semantic class {vocabulary_name!r} is already built in; use the pool entry"
                )
        if scope == "signal":
            signal = next(
                (
                    item for item in interface.get("signals", [])
                    if isinstance(item, Mapping) and str(item.get("name", "")) == name
                ),
                None,
            )
            field = "role" if pool == "signal_role" else "semantic_class"
            if signal is not None and signal.get(field) != vocabulary_name:
                errors.append(
                    f"contract vocabulary extension {request['id']!r} names {field} "
                    f"{vocabulary_name!r}, but signal {name!r} declares {signal.get(field)!r}"
                )
    for operation in architecture.get("operations", []):
        if not isinstance(operation, Mapping):
            continue
        operation_name = str(operation.get("name", ""))
        arithmetic = operation.get("arithmetic", {})
        if isinstance(arithmetic, Mapping) and arithmetic.get("extension_request"):
            identity = str(arithmetic["extension_request"])
            request = requests_by_id.get(identity)
            if arithmetic.get("classifier_profile") != "llm_extension":
                errors.append(
                    f"operation {operation_name!r}.arithmetic.extension_request is only "
                    "valid with classifier_profile 'llm_extension'"
                )
            elif request is None:
                errors.append(
                    f"operation {operation_name!r}.arithmetic references missing "
                    f"verification extension {identity!r}"
                )
            elif request.get("domain") != "operation" or request.get("target") != {
                "scope": "operation", "name": operation_name,
            }:
                errors.append(
                    f"arithmetic extension {identity!r} must be an operation-domain "
                    f"request targeting operation {operation_name!r}"
                )
        lifecycle_policy = operation.get("lifecycle_policy", {})
        if not isinstance(lifecycle_policy, Mapping):
            continue
        for field, value in lifecycle_policy.items():
            if not isinstance(value, Mapping) or set(value) != {"extension_request"}:
                continue
            identity = str(value.get("extension_request", ""))
            request = requests_by_id.get(identity)
            if request is None:
                errors.append(
                    f"operation {operation.get('name')!r}.lifecycle_policy.{field} "
                    f"references missing verification extension {identity!r}"
                )
                continue
            if request.get("domain") != "lifecycle":
                errors.append(
                    f"lifecycle policy extension {identity!r} must belong to lifecycle domain"
                )
            target = request.get("target", {})
            if target != {"scope": "operation", "name": str(operation.get("name", ""))}:
                errors.append(
                    f"lifecycle policy extension {identity!r} must target operation {operation.get('name')!r}"
                )
            expected_path = f"/operations/{operation.get('name')}/lifecycle_policy/{field}"
            if expected_path not in request.get("replaces_contract_paths", []):
                errors.append(
                    f"lifecycle policy extension {identity!r} must list {expected_path!r} "
                    "in replaces_contract_paths"
                )
    for data_object in architecture.get("data_objects", []):
        if not isinstance(data_object, Mapping):
            continue
        serialization = data_object.get("serialization", {})
        if not isinstance(serialization, Mapping) or not serialization.get(
            "extension_request"
        ):
            continue
        identity = str(serialization["extension_request"])
        name = str(data_object.get("name", ""))
        request = requests_by_id.get(identity)
        if serialization.get("kind") != "llm_extension":
            errors.append(
                f"data object {name!r}.serialization.extension_request is only "
                "valid with kind 'llm_extension'"
            )
        elif request is None:
            errors.append(
                f"data object {name!r}.serialization references missing verification "
                f"extension {identity!r}"
            )
        elif request.get("domain") != "operation" or request.get("target") != {
            "scope": "data_object", "name": name,
        }:
            errors.append(
                f"serialization extension {identity!r} must be an operation-domain "
                f"request targeting data object {name!r}"
            )
    # Validate the reverse edge as well.  Without this check an Architect can
    # request a replacement for (for example) completion_style while leaving
    # the built-in value in the policy.  The Verifier would then implement the
    # extension while the deterministic plan continued to enforce the old
    # behavior, violating field-level ownership in both directions.
    operations_by_name = {
        str(item.get("name", "")): item
        for item in architecture.get("operations", [])
        if isinstance(item, Mapping)
    }
    for request in requests:
        if request.get("domain") != "lifecycle":
            continue
        replacements = list(request.get("replaces_contract_paths", []))
        if not replacements:
            continue  # Additive lifecycle behavior needs no policy sentinel.
        target = request.get("target", {})
        operation_name = str(target.get("name", ""))
        prefix = f"/operations/{operation_name}/lifecycle_policy/"
        operation = operations_by_name.get(operation_name, {})
        policy = operation.get("lifecycle_policy", {})
        for path in replacements:
            if not str(path).startswith(prefix):
                errors.append(
                    f"lifecycle extension {request['id']!r} replacement {path!r} "
                    f"must name a lifecycle_policy field on operation {operation_name!r}"
                )
                continue
            field = str(path)[len(prefix):]
            value = policy.get(field) if isinstance(policy, Mapping) else None
            if value != {"extension_request": request["id"]}:
                errors.append(
                    f"lifecycle extension {request['id']!r} replaces {path!r}, but "
                    f"that field does not reference the request"
                )
    try:
        role_extensions, semantic_extensions = interface_vocabulary_extensions(
            architecture
        )
    except ValueError:
        role_extensions, semantic_extensions = {}, {}
    declared_roles = {
        str(item.get("role", ""))
        for item in interface.get("signals", [])
        if isinstance(item, Mapping)
    }
    declared_classes = {
        str(item.get("semantic_class", ""))
        for item in interface.get("signals", [])
        if isinstance(item, Mapping) and item.get("semantic_class")
    }
    for name in role_extensions:
        if name not in declared_roles:
            errors.append(
                f"contract-local signal role {name!r} is not used by any interface signal"
            )
    allowed_roles = known_roles | set(role_extensions)
    for name, definition in semantic_extensions.items():
        if name not in declared_classes:
            errors.append(
                f"contract-local semantic class {name!r} is not used by any interface signal"
            )
        unknown_allowed = sorted(
            set(map(str, definition.get("allowed_roles", []))) - allowed_roles
        )
        if unknown_allowed:
            errors.append(
                f"semantic class extension {name!r} has unknown allowed_roles {unknown_allowed}"
            )
    return errors


def _python_symbols(sources: Mapping[str, str]) -> dict[str, set[str]]:
    symbols: dict[str, set[str]] = {}
    for path, content in sources.items():
        try:
            tree = ast.parse(content, filename=path)
        except SyntaxError:
            continue
        symbols[path] = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
    return symbols


def _python_module_values(sources: Mapping[str, str]) -> dict[str, set[str]]:
    """Return module-scope names bound to data rather than functions."""

    values: dict[str, set[str]] = {}
    for path, content in sources.items():
        try:
            tree = ast.parse(content, filename=path)
        except SyntaxError:
            continue
        names: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        values[path] = names
    return values


def _python_function_nodes(
    sources: Mapping[str, str],
) -> dict[str, dict[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Return module-level functions for lightweight anti-placeholder checks.

    This is deliberately not a semantic proof.  It only prevents an extension
    bundle from satisfying the authoring boundary with the exact no-op pattern
    that previously passed: an assertion returning ``None``, a constant
    coverage result, and an async stimulus function that never awaits anything.
    Runtime simulation and negative controls remain the authority for behavior.
    """

    result: dict[str, dict[str, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for path, content in sources.items():
        try:
            tree = ast.parse(content, filename=path)
        except SyntaxError:
            continue
        result[path] = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
    return result


def _reads_parameter(value: ast.AST, parameters: set[str]) -> bool:
    """Recognize transparent field reads, never arbitrary calls or literals."""
    if isinstance(value, ast.Name):
        return value.id in parameters
    if isinstance(value, (ast.Subscript, ast.Attribute)):
        return _reads_parameter(value.value, parameters)
    return False


def _assertion_has_observable_decision(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    functions: Mapping[str, ast.FunctionDef | ast.AsyncFunctionDef] | None = None,
    visited: frozenset[str] = frozenset(),
    failure_only: bool = False,
) -> bool:
    if any(
        isinstance(child, (ast.Assert, ast.Raise) if failure_only
                   else (ast.Assert, ast.Raise, ast.Compare, ast.BoolOp))
        for child in ast.walk(node)
    ):
        return True
    # A transparent same-module wrapper can return a real helper's decision.
    # Also recognize executed helpers that raise on failure. An ignored boolean
    # decision is not a failure, unlike an assert/raise propagated by a helper.
    # Follow calls with forwarded inputs, never unrelated helpers,
    # unresolved imports or recursive cycles. This remains a structural check;
    # simulation must establish the actual property and observation provenance.
    inputs = {arg.arg for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]}
    seen = visited | {node.name}
    for child in ast.walk(node):
        call = child.value if isinstance(child, (ast.Return, ast.Expr)) else None
        awaited = isinstance(call, ast.Await)
        if awaited:
            call = call.value
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
            continue
        helper = (functions or {}).get(call.func.id)
        values = [*call.args, *(keyword.value for keyword in call.keywords)]
        if (helper is not None and helper.name not in seen
                and (not isinstance(helper, ast.AsyncFunctionDef) or awaited)
                and any(_reads_parameter(value, inputs) for value in values)
                and _assertion_has_observable_decision(
                    helper, functions, seen,
                    failure_only=failure_only or isinstance(child, ast.Expr),
                )):
            return True
    return False


def _tautological_equalities(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[int]:
    """Reject exact integer-observation self-equality, not prove the checker.

    Only pure reads/int conversions qualify; do not conflate two side-effecting
    calls or reject IEEE ``x != x`` NaN tests as vacuous.
    """
    def pure_read(value: ast.AST) -> bool:
        if isinstance(value, (ast.Name, ast.Constant)):
            return True
        if isinstance(value, ast.Subscript):
            return pure_read(value.value) and pure_read(value.slice)
        return (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                and value.func.id in {"int", "bool"} and len(value.args) == 1
                and not value.keywords and pure_read(value.args[0]))

    return [child.lineno for child in ast.walk(node)
            if isinstance(child, ast.Compare) and len(child.ops) == 1
            and isinstance(child.ops[0], ast.Eq) and pure_read(child.left)
            and ast.dump(child.left, include_attributes=False)
            == ast.dump(child.comparators[0], include_attributes=False)]


def _coverage_is_data_dependent(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    functions: Mapping[str, ast.FunctionDef | ast.AsyncFunctionDef] | None = None,
    configuration_parameters: frozenset[str] = frozenset(),
    visited: frozenset[str] = frozenset(),
) -> bool:
    """Reject literal/aliased constant hits; retain measured guarded classifiers.

    This is bounded structural dependency, not proof of the mathematical bin.
    Runtime coverage still checks applicability and the actual declared hits.
    """
    parameters = {arg.arg for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]}
    parameters -= configuration_parameters
    parents = {child: parent for parent in ast.walk(node) for child in ast.iter_child_nodes(parent)}

    def dependent(value, before, seen=frozenset()):
        if value is None or len(seen) > 24:
            return False
        if isinstance(value, ast.Name):
            if value.id in seen:
                return False
            flow = Flow(node, before)
            assigned = flow.single_definition(value.id)
            if assigned is None and value.id in parameters:
                return True
            if assigned is not None and dependent(assigned, getattr(assigned, 'lineno', before), seen | {value.id}):
                return True
            if assigned is None:
                if any(dependent(item, statement.lineno, seen | {value.id})
                       for item, statement in flow.definitions.get(value.id, [])):
                    return True
                for loop in ast.walk(node):
                    if (isinstance(loop, (ast.For, ast.AsyncFor))
                            and loop.lineno < before <= getattr(loop, 'end_lineno', loop.lineno)
                            and any(isinstance(part, ast.Name) and part.id == value.id for part in ast.walk(loop.target))
                            and dependent(loop.iter, loop.lineno, seen | {value.id})):
                        return True
            # A measured predicate may latch a literal flag (``if sample:
            # seen = True``), then classify the flag after the loop. Its value
            # depends on the controlling observation, not on the literal RHS.
            # When an unconditional later rebind dominates this use, inspect
            # only that store so an overwritten flag cannot retain old credit.
            for item, statement in flow.definitions.get(value.id, []):
                if assigned is not None and item is not assigned:
                    continue
                current = statement
                while current in parents:
                    parent = parents[current]
                    guard = (parent.test if isinstance(parent, ast.If)
                             and (current in parent.body or current in parent.orelse)
                             else parent.iter if isinstance(parent, (ast.For, ast.AsyncFor))
                             and current in parent.body else None)
                    if guard is not None and dependent(guard, parent.lineno, seen | {value.id}):
                        return True
                    current = parent
            # A set of literal bin names is data-dependent only when insertion
            # is guarded by observed data, not merely assigned to a local name.
            for event in ast.walk(node):
                is_collection_update = (isinstance(event, ast.Call)
                    and isinstance(event.func, ast.Attribute)
                    and isinstance(event.func.value, ast.Name) and event.func.value.id == value.id
                    and event.func.attr in {'add', 'update', 'append', 'extend'})
                is_counter_update = (isinstance(event, ast.AugAssign)
                    and isinstance(event.target, ast.Name) and event.target.id == value.id)
                if not ((is_collection_update or is_counter_update) and event.lineno < before):
                    continue
                if assigned is not None and event.lineno <= getattr(assigned, 'lineno', 0):
                    continue
                update_values = event.args if is_collection_update else [event.value]
                if any(dependent(arg, event.lineno, seen | {value.id}) for arg in update_values):
                    return True
                current = event
                while current in parents:
                    parent = parents[current]
                    guard = parent.test if isinstance(parent, ast.If) and current in parent.body else parent.iter if isinstance(parent, (ast.For, ast.AsyncFor)) and current in parent.body else None
                    if guard is not None and dependent(guard, parent.lineno, seen | {value.id}):
                        return True
                    current = parent
            return False
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            helper = (functions or {}).get(value.func.id)
            if helper is not None:
                return (helper.name not in visited | {node.name}
                        and any(dependent(arg, before, seen) for arg in [*value.args, *(k.value for k in value.keywords)])
                        and _coverage_is_data_dependent(helper, functions,
                            visited=visited | {node.name}))
        return any(dependent(child, before, seen) for child in ast.iter_child_nodes(value))

    for returned in (item for item in ast.walk(node) if isinstance(item, ast.Return)):
        if dependent(returned.value, returned.lineno):
            return True
        current = returned
        while current in parents:
            parent = parents[current]
            guard = parent.test if isinstance(parent, ast.If) and current in parent.body else None
            if guard is not None and dependent(guard, parent.lineno):
                return True
            current = parent
    return False


def _stimulus_is_executable(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    return isinstance(node, ast.AsyncFunctionDef) and any(
        isinstance(child, ast.Await) for child in ast.walk(node)
    )


_PASSIVE_TRIGGER_NAMES = {
    "ClockCycles", "Edge", "FallingEdge", "ReadOnly", "ReadWrite",
    "RisingEdge", "Timer", "Trigger", "ValueChange",
}

_ASYNC_TASK_SCHEDULER_NAMES = {"create_task", "ensure_future", "start_soon"}


def _called_leaf_name(call: ast.Call) -> str:
    called = call.func
    if isinstance(called, ast.Name):
        return called.id
    if isinstance(called, ast.Attribute) and not isinstance(called.value, ast.Call):
        return called.attr
    return ""


def _stimulus_drives_or_delegates(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    """Reject an extension stimulus that only waits and returns a marker.

    A real directed stimulus either writes a DUT signal itself or awaits a
    non-trigger helper/driver.  Merely awaiting Timer/RisingEdge cannot create
    the extension scenario and previously let inert API-generated bundles pass.
    """

    for child in ast.walk(node):
        if isinstance(child, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = child.targets if isinstance(child, ast.Assign) else [child.target]
            if any(
                isinstance(descendant, ast.Attribute)
                and descendant.attr == "value"
                for target in targets
                for descendant in ast.walk(target)
            ):
                return True
        if not isinstance(child, ast.Await) or not isinstance(child.value, ast.Call):
            continue
        name = _called_leaf_name(child.value)
        if name and name not in _PASSIVE_TRIGGER_NAMES:
            return True
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        if _called_leaf_name(child) not in _ASYNC_TASK_SCHEDULER_NAMES or not child.args:
            continue
        scheduled = child.args[0]
        if not isinstance(scheduled, ast.Call):
            continue
        scheduled_name = _called_leaf_name(scheduled)
        if scheduled_name and scheduled_name not in _PASSIVE_TRIGGER_NAMES:
            return True
    return False


def _implementation_uses_parameter(
    node: ast.FunctionDef | ast.AsyncFunctionDef, parameter: str,
) -> bool:
    """Return whether executable code consumes one declared configuration key."""

    parents = {
        child: parent
        for parent in ast.walk(node)
        for child in ast.iter_child_nodes(parent)
    }
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
            if child.id == parameter:
                parent = parents.get(child)
                if isinstance(parent, (ast.Assign, ast.AnnAssign)):
                    targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
                    if all(isinstance(target, ast.Name) and target.id == "_" for target in targets):
                        continue
                return True
        elif isinstance(child, ast.Attribute) and child.attr == parameter:
            return True
        elif isinstance(child, ast.Constant) and child.value == parameter:
            return True
        elif isinstance(child, ast.keyword) and child.arg == parameter:
            return True
    return False


def _temporal_stimulus_uses_schedule_parameter(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    parameters: set[str],
) -> bool:
    """Require a temporal stimulus bound to shape a loop/clock wait/driver call."""

    # Follow unambiguous local aliases (including closure reads) such as
    # wait_cycles = first_wait if index == 0 else second_wait. An overwritten
    # variable is not evidence that its original parameter still shapes a wait.
    assignments: dict[str, list[ast.AST]] = {}
    for child in ast.walk(node):
        if isinstance(child, (ast.Assign, ast.AnnAssign)):
            targets = child.targets if isinstance(child, ast.Assign) else [child.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name) and child.value is not None:
                assignments.setdefault(targets[0].id, []).append(child.value)
    schedule_names = set(parameters)
    for _ in range(len(assignments)):
        additions = {name for name, values in assignments.items() if len(values) == 1
                     and any(isinstance(value, ast.Name) and value.id in schedule_names
                             for value in ast.walk(values[0]))}
        if additions <= schedule_names:
            break
        schedule_names.update(additions)

    # A bounded responder may count observed access edges and choose ready=0/1
    # with ``if elapsed < wait_cycles`` rather than ``range(wait_cycles)``.
    # Recognize that real scheduling shape without accepting a parameter merely
    # printed, compared, or used in two identical branches.
    parents = {child: parent for parent in ast.walk(node) for child in ast.iter_child_nodes(parent)}
    branch_schedule_names = schedule_names - set(assignments).intersection(parameters)

    def port_writes(statements):
        writes = {}
        for statement in statements:
            for item in ast.walk(statement):
                if not isinstance(item, (ast.Assign, ast.AnnAssign)) or item.value is None:
                    continue
                targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                for target in targets:
                    if (isinstance(target, ast.Attribute) and target.attr == "value"
                            and isinstance(target.value, ast.Attribute)
                            and isinstance(target.value.value, ast.Name) and target.value.value.id == "dut"):
                        writes.setdefault(ast.dump(target), set()).add(ast.dump(item.value))
        return writes

    for condition in ast.walk(node):
        if not isinstance(condition, ast.If):
            continue
        loaded = {n.id for n in ast.walk(condition.test) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        if not loaded & branch_schedule_names:
            continue
        loop = parents.get(condition)
        while loop is not None and not isinstance(loop, (ast.For, ast.AsyncFor, ast.While)):
            loop = parents.get(loop)
        if loop is None or not any(
            isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
            and isinstance(n.value.func, ast.Name) and n.value.func.id in {"RisingEdge", "FallingEdge", "ClockCycles"}
            for n in ast.walk(loop)
        ):
            continue
        counters = {name for name in loaded - schedule_names
                    if len(assignments.get(name, [])) == 1
                    and isinstance(assignments[name][0], ast.Constant)
                    and type(assignments[name][0].value) is int}
        if not any(isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name)
                   and n.target.id in counters and isinstance(n.op, ast.Add)
                   and isinstance(n.value, ast.Constant) and type(n.value.value) is int and n.value.value > 0
                   for n in ast.walk(loop)):
            continue
        yes, no = port_writes(condition.body), port_writes(condition.orelse)
        if any(yes[name] != no[name] for name in yes.keys() & no.keys()):
            return True

    for child in ast.walk(node):
        if isinstance(child, (ast.For, ast.AsyncFor)):
            loaded = {
                descendant.id
                for descendant in ast.walk(child.iter)
                if isinstance(descendant, ast.Name) and isinstance(descendant.ctx, ast.Load)
            }
            if loaded & schedule_names:
                return True
        if not isinstance(child, ast.Call):
            continue
        called = (
            child.func.id if isinstance(child.func, ast.Name)
            else child.func.attr if isinstance(child.func, ast.Attribute)
            else ""
        )
        if called in {"ClockCycles", "range"} or called not in _PASSIVE_TRIGGER_NAMES:
            loaded = {
                descendant.id
                for value in [*child.args, *(keyword.value for keyword in child.keywords)]
                for descendant in ast.walk(value)
                if isinstance(descendant, ast.Name) and isinstance(descendant.ctx, ast.Load)
            }
            if loaded & schedule_names:
                return True
    return False


def _schedule_parameter_names(parameters: set[str]) -> set[str]:
    """Separate tunable timing bounds from data or scenario selectors."""
    markers = ("cycle", "latency", "duration", "deadline", "window", "gap", "stall", "delay", "wait")
    return {name for name in parameters if any(marker in name.lower() for marker in markers)}


def _request_requires_temporal_evidence(request: Mapping[str, Any]) -> bool:
    """Recognize requests whose truth depends on more than one sampled instant."""

    parameter_names = " ".join(map(str, request.get("parameters", {}))).lower()
    semantics = request.get("semantics", {})
    semantic_text = " ".join(
        str(value)
        for value in semantics.values()
    ).lower() if isinstance(semantics, Mapping) else ""
    # An arithmetic window or the substring "cycle" in "lifecycle" is not a
    # timing requirement. Keep real sampled ordering/duration requirements.
    parameter_words = re.split(r"[^a-z0-9]+", parameter_names.replace("_", " "))
    timing_words = {"cycle", "cycles", "latency", "duration", "deadline", "gap", "stall", "delay", "wait"}
    return bool(timing_words.intersection(parameter_words)) or bool(re.search(
        r"\b(?:cycles?|latency|duration|deadline|gap|consecutive|following sample|until|remains)\b",
        semantic_text,
    ))


def _function_has_temporal_state(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    sources: Mapping[str, str] | None = None,
    configuration_parameters: frozenset[str] = frozenset(),
) -> bool:
    """Recognize a local monitor/trace implementation rather than one snapshot."""

    temporal_call_markers = (
        "cycle", "sample", "trace", "history", "monitor", "tracker",
        "stall", "count", "collect", "schedule", "epoch",
    )
    for child in ast.walk(node):
        if isinstance(
            child, (ast.Await, ast.For, ast.AsyncFor, ast.While, ast.comprehension)
        ):
            return True
        if isinstance(child, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = child.targets if isinstance(child, ast.Assign) else [child.target]
            if any(
                isinstance(descendant, (ast.Subscript, ast.Attribute))
                for target in targets
                for descendant in ast.walk(target)
            ):
                return True
        if isinstance(child, ast.Call):
            called = (
                child.func.id if isinstance(child.func, ast.Name)
                else child.func.attr if isinstance(child.func, ast.Attribute)
                else ""
            ).lower()
            if any(marker in called for marker in temporal_call_markers):
                return True
    if sources:
        definitions = {}
        for source in sources.values():
            for item in ast.parse(source).body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    definitions.setdefault(item.name, []).append(item)

        def delegated(function, roots, visited):
            for item in ast.walk(function):
                iterator = item.iter if isinstance(item, (ast.For, ast.AsyncFor, ast.comprehension)) else None
                if iterator is not None and any(isinstance(n, ast.Name) and n.id in roots for n in ast.walk(iterator)):
                    return True
                if not (isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
                        and item.func.id not in visited and len(definitions.get(item.func.id, [])) == 1):
                    continue
                helper = definitions[item.func.id][0]
                parameters = [*helper.args.posonlyargs, *helper.args.args]
                supplied = {parameter.arg: value for parameter, value in zip(parameters, item.args)}
                supplied.update({k.arg: k.value for k in item.keywords if k.arg is not None})
                forwarded = {name for name, value in supplied.items() if _reads_parameter(value, roots)}
                if forwarded and delegated(helper, forwarded, visited | {item.func.id}):
                    return True
            return False

        observed = {a.arg for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]} - configuration_parameters - {"dut"}
        if delegated(node, observed, {node.name}):
            return True
    return False


def _call_supplies_temporal_trace(call: ast.Call) -> bool:
    """Recognize an observed trace/count passed into a pure checker/classifier."""

    markers = ("cycle", "sample", "trace", "history", "count", "duration", "latency")
    candidates: list[tuple[str, ast.AST]] = [
        (keyword.arg or "", keyword.value)
        for keyword in call.keywords
        if keyword.arg != "dut"
    ]
    candidates.extend(("", argument) for argument in call.args)
    for name, value in candidates:
        if _is_literal_expression(value):
            continue
        rendered = f"{name} {ast.unparse(value)}".lower()
        if any(marker in rendered for marker in markers):
            return True
    return False


def _coverage_handles_declared_bins(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    calls: Sequence[tuple[ast.Call, ast.AST, dict[ast.AST, ast.AST]]],
    bin_names: Sequence[str],
    source_functions: Mapping[
        str, Mapping[str, ast.FunctionDef | ast.AsyncFunctionDef]
    ],
) -> list[str]:
    """Return declared bin names absent from the executable classifier path."""

    visible_nodes: list[ast.AST] = [node]
    visible_nodes.extend(function for _, function, _ in calls)
    # A generated test may keep protocol/reference mathematics in a separate
    # reference module and expose only a thin coverage wrapper in tests/*.py.
    # Follow the same name-based cross-file call graph used by extension
    # reachability so exact bin literals in a reachable helper count as
    # executable classifier logic.
    definitions: dict[
        str, list[ast.FunctionDef | ast.AsyncFunctionDef]
    ] = {}
    for by_name in source_functions.values():
        for name, function in by_name.items():
            definitions.setdefault(name, []).append(function)
    pending = [
        called
        for visible in visible_nodes
        for called in _called_symbol_names(visible)
    ]
    visited_names: set[str] = set()
    while pending:
        called = pending.pop()
        if called in visited_names:
            continue
        visited_names.add(called)
        for helper in definitions.get(called, []):
            visible_nodes.append(helper)
            pending.extend(_called_symbol_names(helper))
    visible_strings = {
        str(child.value)
        for visible in visible_nodes
        for child in ast.walk(visible)
        if isinstance(child, ast.Constant) and isinstance(child.value, str)
    }
    # Formatting a measured bin index is ordinary Python. Recognize the possible
    # names without evaluating generated expressions; runtime recording still
    # enforces exact declared names and requires every bin to be witnessed.
    patterns = []
    for visible in visible_nodes:
        for child in ast.walk(visible):
            if not isinstance(child, ast.JoinedStr):
                continue
            literals = [part.value for part in child.values
                        if isinstance(part, ast.Constant) and isinstance(part.value, str)]
            if not any(literals):
                continue
            patterns.append("".join(
                re.escape(part.value) if isinstance(part, ast.Constant) and isinstance(part.value, str)
                else ".+" for part in child.values
            ))
    return sorted(name for name in set(map(str, bin_names)) - visible_strings
                  if not any(re.fullmatch(pattern, name) for pattern in patterns))


def _coverage_consumer_asserts_named_bin(
    calls: Sequence[tuple[ast.Call, ast.AST, dict[ast.AST, ast.AST]]],
    bin_names: Sequence[str],
) -> bool:
    """Require a reachable test to demand evidence for a declared positive bin."""

    expected = set(map(str, bin_names))
    for call, function, parents in calls:
        for test, assertion in _positive_assertion_checks(function):
            flow = Flow(function, assertion.lineno)
            for environment in _static_loop_environments(
                assertion, function, parents
            ):
                if required_bin(test, call, flow, expected, environment):
                    return True
    return False


def _coverage_consumer_requires_temporal_trigger(
    implementation: ast.FunctionDef | ast.AsyncFunctionDef,
    calls: Sequence[tuple[ast.Call, ast.AST, dict[ast.AST, ast.AST]]],
    configuration_parameters: frozenset[str] = frozenset(),
) -> bool:
    """Require proof that the temporal event occurred before awarding a bin.

    The guard may live directly inside the classifier or in its reachable test
    consumer. Both forms prevent an idle trace from receiving coverage credit.
    """

    arguments = [*implementation.args.posonlyargs, *implementation.args.args, *implementation.args.kwonlyargs]
    observed_names = {arg.arg for arg in arguments} - set(configuration_parameters) - {"dut"}
    visible_functions = [(None, implementation, observed_names)]
    for call, function, _ in calls:
        supplied = {i: value for i, value in enumerate(call.args)}
        supplied.update({i: keyword.value for keyword in call.keywords
                         for i, argument in enumerate(arguments) if keyword.arg == argument.arg})
        roots = {n.id for i, value in supplied.items() if i < len(arguments) and arguments[i].arg in observed_names
                 for n in ast.walk(value) if isinstance(n, ast.Name)}
        visible_functions.append((call, function, roots))
    for call, function, roots in visible_functions:
        parents = {child: parent for parent in ast.walk(function) for child in ast.iter_child_nodes(parent)}
        for test, assertion in _positive_assertion_checks(function):
            flow = Flow(function, assertion.lineno)
            if positive_witness(test, flow, roots, call):
                return True
            current = assertion
            while current in parents:
                parent = parents[current]
                # An explicit witness check inside the positive observed-event
                # branch is not vacuous. Never use an else/negative branch.
                if (isinstance(parent, ast.If) and current in parent.body
                        and positive_witness(parent.test, flow, roots, call)):
                    return True
                current = parent
    return False


def _resolve_static_literal(value: ast.AST, variables: Mapping[str, Any]) -> Any:
    """Read literal scenario tables/aliases without eval or generated imports."""
    if isinstance(value, ast.Name) and value.id in variables:
        return variables[value.id]
    if isinstance(value, (ast.List, ast.Tuple)):
        if len(value.elts) > 8192:
            raise ValueError("Scenario sequence exceeds static bound")
        items = [_resolve_static_literal(item, variables) for item in value.elts]
        return tuple(items) if isinstance(value, ast.Tuple) else items
    if isinstance(value, ast.BinOp):
        left = _resolve_static_literal(value.left, variables)
        right = _resolve_static_literal(value.right, variables)
        if type(left) is int and type(right) is int:
            if max(left.bit_length(), right.bit_length()) > 4096:
                raise ValueError("Scenario integer exceeds static bound")
            if isinstance(value.op, ast.Add):
                result = left + right
            elif isinstance(value.op, ast.Sub):
                result = left - right
            elif isinstance(value.op, ast.Mult):
                result = left * right
            elif isinstance(value.op, (ast.FloorDiv, ast.Mod)) and right:
                result = left // right if isinstance(value.op, ast.FloorDiv) else left % right
            else:
                raise ValueError("Unsupported scenario arithmetic")
            if result.bit_length() <= 4096:
                return result
        elif isinstance(left, (list, tuple, str)):
            if (isinstance(value.op, ast.Mult) and type(right) is int
                    and 0 <= right <= 8192 and len(left) * right <= 8192):
                return left * right
            if (isinstance(value.op, ast.Add) and type(right) is type(left)
                    and len(left) + len(right) <= 8192):
                return left + right
        raise ValueError("Unsupported or oversized scenario expression")
    if isinstance(value, ast.Subscript):
        container = _resolve_static_literal(value.value, variables)
        key = _resolve_static_literal(value.slice, variables)
        if not isinstance(container, (dict, list, tuple, str)) or not isinstance(key, (str, int)):
            raise ValueError("Nonliteral scenario table index")
        try:
            return container[key]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Unknown scenario table item") from exc
    if isinstance(value, ast.Dict):
        result = {}
        for key, item in zip(value.keys, value.values):
            if key is None:
                result.update(_resolve_static_literal(item, variables))
            else:
                result[_resolve_static_literal(key, variables)] = _resolve_static_literal(item, variables)
        return result
    return ast.literal_eval(value)


def _module_scenario_constants(parents: Mapping[ast.AST, ast.AST]) -> dict[str, Any]:
    module = next((p for p in parents.values() if isinstance(p, ast.Module)), None)
    if module is None:
        return {}
    definitions: dict[str, list[ast.AST]] = {}
    for statement in module.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)) or statement.value is None:
            continue
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        if len(targets) == 1 and isinstance(targets[0], ast.Name):
            definitions.setdefault(targets[0].id, []).append(statement.value)
    invalid = set()

    def analyze_scope(scope, inherited):
        nodes, children = [], []

        class ScopeVisitor(ast.NodeVisitor):
            def generic_visit(self, node):
                nodes.append(node)
                super().generic_visit(node)

            def visit_FunctionDef(self, node):
                if node is scope:
                    self.generic_visit(node)
                else:
                    children.append(node)

            visit_AsyncFunctionDef = visit_FunctionDef

        ScopeVisitor().visit(scope)
        environment = {name: set(roots) for name, roots in inherited.items()}
        globals_written = {name for node in nodes if isinstance(node, ast.Global) for name in node.names}
        if not isinstance(scope, ast.Module):
            shadows = {node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
            shadows.update(node.arg for node in nodes if isinstance(node, ast.arg))
            for name in shadows - globals_written:
                environment[name] = set()

        def roots(value):
            if isinstance(value, ast.Name):
                return environment.get(value.id, set())
            if isinstance(value, ast.Subscript):
                return roots(value.value)
            if isinstance(value, ast.IfExp):
                return roots(value.body) | roots(value.orelse)
            return set()  # A computed function result is not an alias by name.

        assignments = [node for node in nodes if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None]
        for _ in range(len(assignments)):
            changed = False
            for assignment in assignments:
                targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        previous = environment.get(target.id, set())
                        updated = previous | roots(assignment.value)
                        changed |= updated != previous
                        environment[target.id] = updated
            if not changed:
                break
        for node in nodes:
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Subscript):
                        invalid.update(roots(target.value))
                    elif isinstance(target, ast.Name) and target.id in globals_written:
                        invalid.add(target.id)
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"update", "clear", "pop", "popitem", "setdefault", "append", "extend", "remove"}):
                invalid.update(roots(node.func.value))
        for child in children:
            analyze_scope(child, environment)

    analyze_scope(module, {name: {name} for name in definitions})
    result = {}
    for name, values in definitions.items():
        if len(values) != 1 or name in invalid:
            continue
        try:
            result[name] = _resolve_static_literal(values[0], result)
        except (ValueError, TypeError, SyntaxError):
            continue
    return result


def _literal_call_bindings(
    call: ast.Call,
    implementation: ast.FunctionDef | ast.AsyncFunctionDef,
    variables: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return statically known argument values for one implementation call."""

    variables = variables or {}

    def resolve(value: ast.AST) -> Any:
        return _resolve_static_literal(value, variables)

    positional = [
        argument.arg
        for argument in (
            implementation.args.posonlyargs + implementation.args.args
        )
    ]
    bindings: dict[str, Any] = {}
    defaults = implementation.args.defaults
    if defaults:
        for name, default in zip(positional[-len(defaults):], defaults):
            try:
                bindings[name] = resolve(default)
            except (ValueError, TypeError, SyntaxError):
                pass
    for argument, default in zip(implementation.args.kwonlyargs, implementation.args.kw_defaults):
        if default is not None:
            try:
                bindings[argument.arg] = resolve(default)
            except (ValueError, TypeError, SyntaxError):
                pass
    for name, value in zip(positional, call.args):
        try:
            bindings[name] = resolve(value)
        except (ValueError, TypeError, SyntaxError):
            bindings.pop(name, None)
    for keyword in call.keywords:
        if keyword.arg is None:
            try:
                expanded = resolve(keyword.value)
                if isinstance(expanded, dict) and all(isinstance(key, str) for key in expanded):
                    bindings.update(expanded)
            except (ValueError, TypeError, SyntaxError):
                pass
            continue
        try:
            bindings[keyword.arg] = resolve(keyword.value)
        except (ValueError, TypeError, SyntaxError):
            bindings.pop(keyword.arg, None)
    return bindings


def _bind_static_target(target: ast.AST, value: Any) -> dict[str, Any] | None:
    if isinstance(target, ast.Name):
        return {target.id: value}
    if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (tuple, list)):
        if len(target.elts) != len(value):
            return None
        result: dict[str, Any] = {}
        for child, item in zip(target.elts, value):
            bound = _bind_static_target(child, item)
            if bound is None:
                return None
            result.update(bound)
        return result
    return None


def _static_loop_environments(
    node: ast.AST,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    parents: Mapping[ast.AST, ast.AST],
    variables: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Expand a simple literal scenario table surrounding one expression."""

    constants: dict[str, Any] = dict(variables or {})
    for statement in function.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            continue
        try:
            constants[targets[0].id] = _resolve_static_literal(statement.value, constants)
        except (ValueError, TypeError, SyntaxError):
            continue

    current: ast.AST = node
    loops: list[ast.For | ast.AsyncFor] = []
    while current in parents:
        current = parents[current]
        if isinstance(current, (ast.For, ast.AsyncFor)):
            loops.append(current)
        if current is function:
            break
    environments: list[dict[str, Any]] = [{}]
    for loop in reversed(loops):
        try:
            if (isinstance(loop.iter, ast.Call) and isinstance(loop.iter.func, ast.Name)
                    and loop.iter.func.id == "range" and not loop.iter.keywords):
                module = next((p for p in parents.values() if isinstance(p, ast.Module)), function)
                if any((isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == "range")
                       or isinstance(n, ast.arg) and n.arg == "range"
                       or isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == "range"
                       or isinstance(n, ast.alias) and (n.asname or n.name) == "range"
                       for n in ast.walk(module)):
                    return []
                arguments = [_resolve_static_literal(a, constants) for a in loop.iter.args]
                if not 1 <= len(arguments) <= 3 or not all(type(a) is int for a in arguments):
                    return []
                values = range(*arguments)
            else:
                values = _resolve_static_literal(loop.iter, constants)
        except (ValueError, TypeError, SyntaxError, KeyError):
            return environments
        if not isinstance(values, (tuple, list, range)):
            return environments
        try:
            size = len(values)
        except OverflowError:
            return []
        if not size or size * len(environments) > 256:
            return []
        expanded: list[dict[str, Any]] = []
        for environment in environments:
            for value in values:
                bound = _bind_static_target(loop.target, value)
                if bound is not None:
                    expanded.append({**environment, **bound})
        if expanded:
            environments = expanded
    return environments


def _literal_assignments_before_call(
    call: ast.Call,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    variables: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve simple local constants assigned before a direct helper call.

    Verifier-authored tests commonly name a contract value once and pass that
    variable to assertion, coverage, and stimulus helpers. Treating only inline
    literals as exact scenario evidence creates a false rejection even though
    ``stall_cycles = 2; await helper(..., stall_cycles)`` is statically identical
    to the inline spelling.
    """

    call_line = getattr(call, "lineno", 0)
    candidates: dict[str, list[Any]] = {}
    invalid: set[str] = set()
    known = dict(variables or {})

    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            if node is function:
                for statement in node.body:
                    self.visit(statement)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            if node is function:
                for statement in node.body:
                    self.visit(statement)

        def _record(self, node: ast.Assign | ast.AnnAssign) -> None:
            if getattr(node, "lineno", call_line + 1) >= call_line:
                return
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) != 1 or not isinstance(targets[0], ast.Name):
                return
            name = targets[0].id
            try:
                value = _resolve_static_literal(node.value, known)
                candidates.setdefault(name, []).append(value)
                known[name] = value
            except (ValueError, TypeError, SyntaxError):
                invalid.add(name)
                known.pop(name, None)

        def visit_Assign(self, node: ast.Assign) -> None:
            self._record(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            self._record(node)

        def visit_Lambda(self, node: ast.Lambda) -> None:
            return

    Visitor().visit(function)
    constants: dict[str, Any] = {}
    for name, values in candidates.items():
        if name in invalid or not values:
            continue
        if all(value == values[0] for value in values[1:]):
            constants[name] = values[0]
    return constants


def _internal_scenario_bindings(
    implementation: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[dict[str, Any]]:
    """Resolve literal scenario-table rows that feed an awaited local helper.

    This accepts a reusable stimulus that owns its scenario loop internally,
    while rejecting a table that is merely declared or asserted without ever
    shaping executable async work.
    """

    constants: dict[str, Any] = {}
    for statement in implementation.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            continue
        try:
            value = ast.literal_eval(statement.value)
        except (ValueError, TypeError, SyntaxError):
            continue
        if isinstance(value, (tuple, list)):
            constants[targets[0].id] = value

    bindings: list[dict[str, Any]] = []
    for loop in ast.walk(implementation):
        if not isinstance(loop, (ast.For, ast.AsyncFor)):
            continue
        try:
            rows = (
                constants[loop.iter.id]
                if isinstance(loop.iter, ast.Name) and loop.iter.id in constants
                else ast.literal_eval(loop.iter)
            )
        except (ValueError, TypeError, SyntaxError, KeyError):
            continue
        if not isinstance(rows, (tuple, list)):
            continue
        awaited_calls = [
            child.value
            for statement in loop.body
            for child in ast.walk(statement)
            if isinstance(child, ast.Await) and isinstance(child.value, ast.Call)
        ]
        if not awaited_calls:
            continue
        for row in rows:
            environment = _bind_static_target(loop.target, row)
            if environment is None:
                continue
            consumed = {
                child.id
                for call in awaited_calls
                for value in [*call.args, *(keyword.value for keyword in call.keywords)]
                for child in ast.walk(value)
                if isinstance(child, ast.Name) and child.id in environment
            }
            if consumed:
                bindings.append({name: environment[name] for name in consumed})
    return bindings


def _unexercised_scenarios(
    implementation: ast.FunctionDef | ast.AsyncFunctionDef,
    calls: Sequence[tuple[ast.Call, ast.AST, dict[ast.AST, ast.AST]]],
    scenarios: Sequence[Mapping[str, Any]],
    sources: Mapping[str, str] | None = None,
) -> list[str]:
    """Return scenarios with no statically resolved execution binding."""

    def same_value(actual, expected):
        # JSON has one sequence representation; Python Sequence APIs also
        # accept tuples. Preserve order and every nested value, never sets.
        if isinstance(actual, (list, tuple)) and isinstance(expected, (list, tuple)):
            return len(actual) == len(expected) and all(same_value(a, e) for a, e in zip(actual, expected))
        if isinstance(actual, dict) and isinstance(expected, dict):
            return actual.keys() == expected.keys() and all(same_value(actual[k], expected[k]) for k in expected)
        if type(actual) in (int, float) and type(expected) in (int, float):
            return actual == expected
        return type(actual) is type(expected) and actual == expected

    definition_counts: dict[str, int] = {}
    for source in (sources or {}).values():
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                definition_counts[node.name] = definition_counts.get(node.name, 0) + 1

    def environments(call, function, parents, visited=frozenset()):
        if function.name in visited or len(visited) >= 12:
            return []
        inherited = [{}]
        if sources and not (function.name.startswith("test_") or any(
                _decorator_name(d).rsplit(".", 1)[-1] == "test" for d in function.decorator_list)):
            # Follow only uniquely defined helpers. An ambiguous same-name
            # function cannot supply another module's scenario constants.
            if definition_counts.get(function.name) != 1:
                return []
            inherited = []
            for outer, owner, ancestry in _extension_symbol_calls(sources, function.name):
                for values in environments(outer, owner, ancestry, visited | {function.name}):
                    inherited.append(_literal_call_bindings(outer, function, values))
                    if len(inherited) >= 256:
                        break
        result = []
        for values in inherited:
            module = _module_scenario_constants(parents)
            for loop in _static_loop_environments(call, function, parents, {**module, **values}):
                local = _literal_assignments_before_call(call, function, {**module, **values, **loop})
                current = {**module, **values, **loop}
                flow = Flow(function, call.lineno)
                written = {n.id for n in ast.walk(function)
                           if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                           and getattr(n, 'lineno', call.lineno) < call.lineno}
                for name in written | flow.mutated:
                    current.pop(name, None)
                # Loop targets are supplied by the enumerated environment;
                # explicit local assignments override those values, never vice versa.
                reassigned = {n.target.id for n in ast.walk(function)
                              if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name)
                              and n.lineno < call.lineno}
                current.update({name: value for name, value in loop.items()
                                if name not in flow.mutated | reassigned})
                current.update({name: value for name, value in local.items()
                                if name not in flow.mutated | reassigned})
                result.append(current)
                if len(result) >= 256:
                    return result
        return result

    call_bindings: list[dict[str, Any]] = []
    for call, function, parents in calls:
        for environment in environments(call, function, parents):
            call_bindings.append(
                _literal_call_bindings(
                    call, implementation, environment,
                )
            )
    call_bindings.extend(_internal_scenario_bindings(implementation))
    missing: list[str] = []
    for scenario in scenarios:
        parameters = scenario.get("parameters", {})
        if not isinstance(parameters, Mapping) or not parameters:
            continue
        if not any(
            all(str(name) in bindings and same_value(bindings[str(name)], value)
                for name, value in parameters.items())
            for bindings in call_bindings
        ):
            missing.append(str(scenario.get("name", "<unnamed>")))
    return missing


def _call_is_started_concurrently(
    call: ast.Call, parents: Mapping[ast.AST, ast.AST],
) -> bool:
    current: ast.AST = call
    while current in parents:
        parent = parents[current]
        if isinstance(parent, ast.Call):
            called = (
                parent.func.id if isinstance(parent.func, ast.Name)
                else parent.func.attr if isinstance(parent.func, ast.Attribute)
                else ""
            )
            if called in {"start_soon", "create_task", "ensure_future"}:
                return True
        if isinstance(parent, (ast.stmt, ast.FunctionDef, ast.AsyncFunctionDef)):
            break
        current = parent
    return False


def _extension_coverage_call_is_recorded(
    call: ast.Call,
    function: ast.AST,
    parents: Mapping[ast.AST, ast.AST],
    request_id: str,
    sources: Mapping[str, str] | None = None,
    coverage_owners: Mapping[str, set[str]] | None = None,
    visited: frozenset[str] = frozenset(),
) -> bool:
    """Recognize the exact classifier-result to trusted-runtime handoff."""

    for candidate in ast.walk(function):
        if not (isinstance(candidate, ast.Call)
                and isinstance(candidate.func, ast.Name)
                and candidate.func.id == "_contract_record_extension_coverage"
                and len(candidate.args) >= 2
                and isinstance(candidate.args[0], ast.Constant)
                and candidate.args[0].value == request_id):
            continue
        if Flow(function, candidate.lineno).bins(candidate.args[1], call):
            return True
    # A shared classifier can be transparently returned through another
    # declared classifier. Follow its result to that wrapper's exact owner,
    # rather than requiring a runtime recorder inside every pure helper.
    if sources and function.name not in visited and len(visited) < 12:
        returned = any(isinstance(item, ast.Return) and item.value is not None
                       and Flow(function, item.lineno).bins(item.value, call)
                       for item in ast.walk(function))
        if returned:
            outer = _extension_symbol_calls(sources, function.name)
            owners = (coverage_owners or {}).get(function.name, {request_id})
            if outer and all(any(_extension_coverage_call_is_recorded(
                    invocation, caller, ancestry, owner, sources, coverage_owners,
                    visited | {function.name}) for owner in owners)
                    for invocation, caller, ancestry in outer):
                return True
    return False


def _component_call_argument(
    call: ast.Call, name: str, required_parameters: Sequence[str]
) -> ast.AST | None:
    """Return one statically supplied component argument by ABI name."""

    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    try:
        position = list(required_parameters).index(name)
    except ValueError:
        return None
    return call.args[position] if position < len(call.args) else None


def _is_statically_empty(node: ast.AST | None) -> bool:
    return bool(
        isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict))
        and not (node.elts if hasattr(node, "elts") else node.keys)
    ) or bool(isinstance(node, ast.Constant) and node.value in {None, ""})


def _result_field_is_asserted(
    call: ast.Call,
    function: ast.AST,
    parents: Mapping[ast.AST, ast.AST],
    field: str,
) -> bool:
    """Recognize direct or assigned checker-result enforcement."""

    return any(required_field(assertion.test, call, Flow(function, assertion.lineno), field)
               for assertion in ast.walk(function) if isinstance(assertion, ast.Assert))


def _failure_appends_to_raised_list(fail, guard, function, parents, shadowed):
    """Recognize a local, append-only error list that necessarily fails its wrapper."""
    if not (
        isinstance(fail, ast.Expr) and isinstance(fail.value, ast.Call)
        and isinstance(fail.value.func, ast.Attribute)
        and isinstance(fail.value.func.value, ast.Name)
        and fail.value.func.attr == "append"
        and len(fail.value.args) == 1 and not fail.value.keywords
    ):
        return False
    error_name = fail.value.func.value.id
    owner = guard
    while isinstance(parents.get(owner), ast.If):
        owner = parents[owner]
    index = function.body.index(owner)
    before, after = function.body[:index], function.body[index + 1:]
    initializations = [
        statement.value for statement in before
        if isinstance(statement, (ast.Assign, ast.AnnAssign))
        and (len(statement.targets) == 1 if isinstance(statement, ast.Assign) else True)
        and isinstance(target := (statement.targets[0] if isinstance(statement, ast.Assign)
                                  else statement.target), ast.Name)
        and target.id == error_name
    ]
    if len(initializations) != 1:
        return False
    initial = initializations[0]
    if not (isinstance(initial, ast.List)
            or "list" not in shadowed and isinstance(initial, ast.Call)
            and isinstance(initial.func, ast.Name) and initial.func.id == "list"
            and len(initial.args) <= 1 and not initial.keywords):
        return False
    nodes = list(ast.walk(function))
    stores = [node for node in nodes if isinstance(node, ast.Name)
              and isinstance(node.ctx, ast.Store) and node.id == error_name]
    if len(stores) != 1 or any(isinstance(node, (ast.Global, ast.Nonlocal)) and error_name in node.names
                               for node in nodes):
        return False
    for position, statement in enumerate(after):
        if (isinstance(statement, ast.If) and isinstance(statement.test, ast.Name)
                and statement.test.id == error_name and len(statement.body) == 1
                and isinstance(statement.body[0], ast.Raise)):
            escaping = (ast.Return, ast.Try, ast.TryStar, ast.With, ast.AsyncWith)
            if any(isinstance(node, escaping) for item in [owner, *after[:position]]
                   for node in ast.walk(item)):
                return False
            raise_statement = statement.body[0]
            in_raise = set(ast.walk(raise_statement))
            for node in nodes:
                if not (isinstance(node, ast.Name) and node.id == error_name and node is not stores[0]):
                    continue
                access = parents.get(node)
                if node is statement.test or node in in_raise:
                    continue
                if not (isinstance(access, ast.Attribute) and access.attr == "append"
                        and isinstance(invocation := parents.get(access), ast.Call)
                        and invocation.func is access and isinstance(parents.get(invocation), ast.Expr)):
                    return False
            return True
    return False


def _result_field_guards_checked_wrapper(
    call: ast.Call, function: ast.AST, parents: Mapping[ast.AST, ast.AST],
    field: str, sources: Mapping[str, str],
) -> bool:
    """Accept a helper failure propagated by a checked Boolean wrapper."""
    # bool(...) is a valid positive-field conversion only when it really is
    # the builtin, not an authored replacement that returns True on failure.
    shadowed = {
        name for name in ("bool", "list")
        if any((isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name)
               or isinstance(n, ast.arg) and n.arg == name
               or isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == name
               or isinstance(n, ast.alias) and (n.asname or n.name) == name
               for source in sources.values() for n in ast.walk(ast.parse(source)))
    }
    if "bool" in shadowed:
        return False
    assignment = parents.get(call)
    if not (isinstance(assignment, ast.Assign) and len(assignment.targets) == 1
            and isinstance(assignment.targets[0], ast.Name)
            and isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))):
        return False
    # A helper can be invoked conditionally (for example, only when payloads
    # exist). Require its failure guard in the very same straight-line suite.
    # Do not traverse loops, exception handlers or finally blocks: they can
    # catch, skip or override failure propagation. This is not path proof.
    owner = parents.get(assignment)
    ancestor = owner
    while ancestor is not function:
        if not isinstance(ancestor, ast.If):
            return False
        ancestor = parents.get(ancestor)
    suite = next((body for body in (owner.body, getattr(owner, "orelse", []))
                  if assignment in body), None)
    if suite is None:
        return False
    result_name = assignment.targets[0].id
    if sum(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == result_name
           for n in ast.walk(function)) != 1:
        return False
    guarded = False
    for statement in suite:
        if isinstance(statement, ast.Return) and statement.lineno > assignment.lineno:
            intervening = suite[suite.index(assignment) + 1:suite.index(statement)]
            if (not any(isinstance(n, (ast.Return, ast.Raise)) for s in intervening for n in ast.walk(s))
                    and required_field(statement.value, call, Flow(function, statement.lineno), field)):
                guarded = True
        if not (isinstance(statement, ast.If) and isinstance(statement.test, ast.UnaryOp)
                and isinstance(statement.test.op, ast.Not) and len(statement.body) == 1):
            continue
        fail = statement.body[0]
        intervening = suite[suite.index(assignment) + 1:suite.index(statement)]
        if (statement.lineno > assignment.lineno
                and not any(isinstance(n, (ast.Return, ast.Raise)) for s in intervening for n in ast.walk(s))
                and required_field(statement.test.operand, call, Flow(function, statement.lineno), field)
                and (isinstance(fail, ast.Raise) or isinstance(fail, ast.Return)
                     and isinstance(fail.value, ast.Constant) and fail.value.value is False
                     or _failure_appends_to_raised_list(fail, statement, function, parents, shadowed))):
            guarded = True
    if not guarded:
        return False
    return any(_call_result_is_consumed(wrapper_call, owner, wrapper_parents, require_assertion=True)
               for wrapper_call, owner, wrapper_parents in _extension_symbol_calls(sources, function.name))


def _result_field_guards_checked_bin(call, function, field, sources):
    """A required returned bin can enforce a helper decision without a second assert."""
    names = tuple(guarded_result_bins(function, call, field))
    return bool(names) and _coverage_consumer_asserts_named_bin(
        _extension_symbol_calls(sources, function.name), names,
    )


def _forwarded_capture_binding_keys(function, capture_call, sources):
    """Recognize literal mapping access in one unambiguous local callee.

    This is an ABI consumption check only, not evidence that those observations
    are checked correctly. Dynamic/imported callees and overwritten inputs do
    not supply statically proven keys.
    """
    definitions={}
    for source in sources.values():
        for node in ast.parse(source).body:
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                definitions.setdefault(node.name,[]).append(node)
    keys=set()
    caller_parents={child:parent for parent in ast.walk(function) for child in ast.iter_child_nodes(parent)}
    for invocation in ast.walk(function):
        if not isinstance(invocation,ast.Call) or not isinstance(invocation.func,ast.Name):
            continue
        owner=caller_parents.get(invocation)
        while owner is not None and not isinstance(owner,(ast.FunctionDef,ast.AsyncFunctionDef,ast.Lambda)):
            owner=caller_parents.get(owner)
        if owner is not function:
            continue
        callees=definitions.get(invocation.func.id,[])
        if len(callees)!=1 or any(isinstance(arg,ast.Starred) for arg in invocation.args) or any(k.arg is None for k in invocation.keywords):
            continue
        callee=callees[0]
        parameters=[*callee.args.posonlyargs,*callee.args.args]
        actuals={p.arg:arg for p,arg in zip(parameters,invocation.args)}
        actuals.update({k.arg:k.value for k in invocation.keywords})
        flow=Flow(function,invocation.lineno)
        forwarded={parameter for parameter,actual in actuals.items() if flow.result(actual,capture_call)}
        parents={child:parent for parent in ast.walk(callee) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(callee):
            if not (isinstance(node,ast.Subscript) and isinstance(node.value,ast.Name)
                    and node.value.id in forwarded and isinstance(node.slice,ast.Constant)
                    and isinstance(node.slice.value,str)):
                continue
            owner=parents.get(node)
            while owner is not None and not isinstance(owner,(ast.FunctionDef,ast.AsyncFunctionDef,ast.Lambda)):
                owner=parents.get(owner)
            callee_flow=Flow(callee,node.lineno)
            if (owner is callee and node.value.id not in callee_flow.definitions
                    and node.value.id not in callee_flow.mutated):
                keys.add(node.slice.value)
    return keys


def _component_invocation_errors(
    sources: Mapping[str, str], component: Mapping[str, Any],
    interface: Mapping[str, Any] | None = None,
) -> list[str]:
    """Apply the selected component ABI's anti-vacuity call constraints."""

    contract = component.get("call_contract", {})
    constraints = contract.get("semantic_constraints", {})
    symbol = str(component.get("entrypoint", "")).rsplit(":", 1)[-1]
    required = tuple(map(str, contract.get("required_parameters", [])))
    calls = _extension_symbol_calls(sources, symbol)
    errors: list[str] = []
    component_id = str(component.get("id", ""))
    parameters = contract.get("parameters")
    if isinstance(parameters, list):
        # Metadata comes from inspect.signature on the trusted catalog
        # entrypoint, never from executing or importing generated source.
        positional = [p["name"] for p in parameters if p["kind"] in {"POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD"}]
        keyword_names = {p["name"] for p in parameters if p["kind"] in {"POSITIONAL_OR_KEYWORD", "KEYWORD_ONLY"}}
        mandatory = {p["name"] for p in parameters if p["required"]}
        varargs = any(p["kind"] == "VAR_POSITIONAL" for p in parameters)
        varkw = any(p["kind"] == "VAR_KEYWORD" for p in parameters)
        for call, _, _ in calls:
            if any(isinstance(arg, ast.Starred) for arg in call.args) or any(k.arg is None for k in call.keywords):
                errors.append(f"component {component_id!r} requires explicit ABI arguments; unpacked arguments cannot be statically bound")
                continue
            named = [k.arg for k in call.keywords]
            bound = set(positional[:len(call.args)])
            problems = []
            if not varargs and len(call.args) > len(positional):
                problems.append("too many positional arguments (keyword-only parameters must be named)")
            if not varkw and set(named) - keyword_names:
                problems.append(f"unexpected keyword(s) {sorted(set(named) - keyword_names)}")
            if bound & set(named) or len(named) != len(set(named)):
                problems.append("multiple values for an argument")
            missing = mandatory - bound - set(named)
            if missing:
                problems.append(f"missing required argument(s) {sorted(missing)}")
            if problems:
                errors.append(f"component {component_id!r} call violates normative ABI: " + "; ".join(problems))
    if component_id in {
        "protocol.driver.contract_event_source",
        "protocol.monitor.contract_event_trace",
    }:
        expected = {
            (
                str(binding.get("profile_name", "")),
                str(binding.get("transaction_name", "")),
            )
            for binding in component.get("runtime_bindings", [])
            if isinstance(binding, Mapping)
        }
        used: set[tuple[str, str]] = set()
        for accessor_call, _, _ in _extension_symbol_calls(
            sources, "_contract_protocol_event_transaction"
        ):
            if len(accessor_call.args) < 2:
                continue
            try:
                profile_name = ast.literal_eval(accessor_call.args[0])
                transaction_name = ast.literal_eval(accessor_call.args[1])
            except (ValueError, TypeError, SyntaxError):
                continue
            if isinstance(profile_name, str) and isinstance(transaction_name, str):
                used.add((profile_name, transaction_name))
        missing = sorted(expected - used)
        if missing:
            errors.append(
                f"component {component_id!r} omits exact contract runtime "
                f"binding(s) {missing}; invoke the generated accessor for every "
                "resolved profile/transaction instead of sampling another clock "
                "domain through an unrelated trace"
            )
        if (
            component_id == "protocol.monitor.contract_event_trace"
            and len(expected) > 1
            and not _extension_symbol_calls(sources, "capture_protocol_event_traces")
        ):
            errors.append(
                "component 'protocol.monitor.contract_event_trace' resolves multiple "
                f"runtime bindings {sorted(expected)}; call "
                "capture_protocol_event_traces once with every exact binding and one "
                "shared unawaited stimulus coroutine. Sequential single-binding "
                "capture_protocol_event_trace calls replay different transactions and "
                "cannot prove cross-domain correlation"
            )
        if component_id == "protocol.monitor.contract_event_trace":
            for call, function, parents in _extension_symbol_calls(
                sources, "capture_protocol_event_traces"
            ):
                bindings_node = _component_call_argument(
                    call, "bindings", ("dut", "bindings", "stimulus")
                )
                if not isinstance(bindings_node, ast.Dict) or any(
                    not isinstance(key, ast.Constant)
                    or not isinstance(key.value, str)
                    or not key.value
                    for key in bindings_node.keys
                ):
                    errors.append(
                        "component 'protocol.monitor.contract_event_trace' bindings "
                        "must be a dict with stable nonempty string keys and "
                        "(profile, transaction) tuple values; the returned evidence "
                        "mapping is indexed by those string keys"
                    )
                    continue
                binding_keys = {str(key.value) for key in bindings_node.keys}
                current: ast.AST = call
                while isinstance(parents.get(current), ast.Await):
                    current = parents[current]
                assignment = parents.get(current)
                result_name = ""
                if (
                    isinstance(assignment, ast.Assign)
                    and len(assignment.targets) == 1
                    and isinstance(assignment.targets[0], ast.Name)
                ):
                    result_name = assignment.targets[0].id
                if not result_name:
                    errors.append(
                        "capture_protocol_event_traces result must be assigned so "
                        "every binding's observed evidence can be consumed"
                    )
                    continue
                used_keys: set[str] = set()
                used_keys.update(_forwarded_capture_binding_keys(function,call,sources))
                extracted_names: dict[str, str] = {}
                for node in ast.walk(function):
                    if not (
                        isinstance(node, ast.Subscript)
                        and isinstance(node.value, ast.Name)
                        and node.value.id == result_name
                    ):
                        continue
                    if not (
                        isinstance(node.slice, ast.Constant)
                        and isinstance(node.slice.value, str)
                    ):
                        errors.append(
                            f"capture_protocol_event_traces result {result_name!r} "
                            "must be indexed by one of its literal string binding keys"
                        )
                        continue
                    key = str(node.slice.value)
                    used_keys.add(key)
                    parent = parents.get(node)
                    if (
                        isinstance(parent, ast.Assign)
                        and len(parent.targets) == 1
                        and isinstance(parent.targets[0], ast.Name)
                    ):
                        extracted_names[key] = parent.targets[0].id
                unknown_keys = sorted(used_keys - binding_keys)
                missing_keys = sorted(binding_keys - used_keys)
                if unknown_keys or missing_keys:
                    errors.append(
                        "capture_protocol_event_traces evidence binding use is "
                        f"incomplete; missing={missing_keys}, unknown={unknown_keys}"
                    )
                for key, name in extracted_names.items():
                    loads = sum(
                        isinstance(node, ast.Name)
                        and isinstance(node.ctx, ast.Load)
                        and node.id == name
                        for node in ast.walk(function)
                    )
                    if loads == 0:
                        errors.append(
                            f"capture_protocol_event_traces evidence for binding "
                            f"{key!r} is assigned to {name!r} but never consumed by "
                            "an assertion or coverage classifier"
                        )
    if not isinstance(constraints, Mapping) or not constraints:
        return errors
    for call, function, parents in calls:
        for name, rule in constraints.get("literal_mapping_arguments", {}).items():
            value = _component_call_argument(call, name, required)
            if value is None:
                continue
            flow = Flow(function, call.lineno)
            if isinstance(value, ast.Name) and value.id not in flow.mutated:
                value = flow.resolve(value)
            try:
                literal = ast.literal_eval(value)
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                # Dynamic mappings still need runtime validation. Never execute
                # generated expressions just to decide their admissibility.
                continue
            if literal is None and rule.get("allow_none"):
                continue
            allowed = set(rule.get("allowed_keys", ()))
            problems = []
            if not isinstance(literal, dict):
                problems.append("must be a mapping")
            else:
                unknown = set(literal) - allowed
                if unknown:
                    problems.append(f"unknown keys {sorted(map(str, unknown))}; allowed keys are {sorted(allowed)}")
                if rule.get("nonnegative_integer_values"):
                    if any(type(item) is not int or item < 0 for item in literal.values()):
                        problems.append("values must be nonnegative integers, not booleans")
                    elif rule.get("positive_total") and sum(literal.values()) <= 0:
                        problems.append("at least one bounded request count must be positive; an all-zero call is not an executable reuse path")
            if problems:
                errors.append(f"component {component_id!r} argument {name!r}: " + "; ".join(problems))
        one_of = tuple(map(str, constraints.get("require_one_of_arguments", [])))
        if one_of and not any(
            (value := _component_call_argument(call, name, required)) is not None
            and not (isinstance(value, ast.Constant) and value.value in (None, False, 0))
            for name in one_of
        ):
            errors.append(f"component {component_id!r} requires a finite completion condition: supply one of {one_of}")
        for name in constraints.get("positive_literal_arguments", []):
            value = _component_call_argument(call, name, required)
            if isinstance(value, ast.Constant) and value.value is not None and (
                isinstance(value.value, bool) or not isinstance(value.value, int) or value.value <= 0
            ):
                errors.append(f"component {component_id!r} argument {name!r} must be positive for required activity")
        direction = constraints.get("channel_direction")
        channel = _component_call_argument(call, "channel", required)
        if direction and isinstance(channel, ast.Name):
            # Resolve only an unambiguous literal assignment. Dynamic bindings
            # remain subject to the driver and actual simulation, never eval.
            definitions = [node.value for content in sources.values()
                           for node in ast.parse(content).body
                           if isinstance(node, (ast.Assign, ast.AnnAssign))
                           and any(isinstance(target, ast.Name) and target.id == channel.id
                                   for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))]
            definitions.extend(node.value for node in ast.walk(function)
                               if isinstance(node, (ast.Assign, ast.AnnAssign))
                               and getattr(node, "lineno", 0) < call.lineno
                               and any(isinstance(target, ast.Name) and target.id == channel.id
                                       for target in (node.targets if isinstance(node, ast.Assign) else [node.target])))
            if len(definitions) == 1:
                channel = definitions[0]
        if direction and isinstance(channel, ast.Dict) and all(isinstance(key, ast.Constant) and isinstance(key.value, str) for key in channel.keys):
            values = {key.value: value for key, value in zip(channel.keys, channel.values)}
            missing = set(constraints.get("channel_binding_keys", [])) - set(values)
            if missing:
                errors.append(f"component {component_id!r} channel binding lacks {sorted(missing)}; use the generated accessor or complete direction/valid/fields mapping")
            if isinstance(values.get("direction"), ast.Constant) and values["direction"].value != direction:
                errors.append(f"component {component_id!r} requires channel direction {direction!r}")
            if isinstance(values.get("fields"), (ast.Constant, ast.List, ast.Tuple, ast.Set)):
                errors.append(f"component {component_id!r} channel fields must be a mapping, not a scalar")
            if interface is not None:
                signal_directions = {str(s.get("name")): s.get("direction")
                                     for s in interface.get("signals", [])}
                producer = "input" if direction == "input" else "output"
                expected_directions = [(values.get("valid"), producer),
                                       (values.get("ready"), "output" if producer == "input" else "input")]
                if isinstance(values.get("fields"), ast.Dict):
                    expected_directions += [(value, producer) for value in values["fields"].values]
                for value, expected_direction in expected_directions:
                    if (isinstance(value, ast.Constant) and isinstance(value.value, str)
                            and value.value and signal_directions.get(value.value) != expected_direction):
                        errors.append(
                            f"component {component_id!r} binds {value.value!r} as a DUT-{expected_direction} "
                            f"signal but the frozen interface declares {signal_directions.get(value.value)!r}; "
                            "never drive a DUT output or invent a channel handshake"
                        )
        for name in map(str, constraints.get("nonempty_arguments", [])):
            if _is_statically_empty(_component_call_argument(call, name, required)):
                errors.append(
                    f"component {component.get('id')!r} argument {name!r} is empty; "
                    "bind independent expected evidence instead of disabling the check"
                )
        for name in map(str, constraints.get("forbid_false_arguments", [])):
            value = _component_call_argument(call, name, required)
            if isinstance(value, ast.Constant) and value.value is False:
                errors.append(
                    f"component {component.get('id')!r} argument {name!r} cannot be "
                    "False in a required verification path"
                )
        result_field = str(constraints.get("assert_result_field", ""))
        if result_field and not (
            _result_field_is_asserted(call, function, parents, result_field)
            or _result_field_guards_checked_wrapper(call, function, parents, result_field, sources)
            or _result_field_guards_checked_bin(call, function, result_field, sources)
        ):
            errors.append(
                f"component {component.get('id')!r} result field {result_field!r} "
                "is not asserted by a reachable test"
            )
    return errors


def _active_drive_signals(function, dut_receiver):
    """Collect explicit nonzero or dynamic writes to a known DUT receiver."""
    driven: set[str] = set()
    for assignment in ast.walk(function):
        if not isinstance(assignment, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            continue
        targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
        for target in targets:
            if not (isinstance(target, ast.Attribute) and target.attr == "value"
                    and isinstance(target.value, ast.Attribute)
                    and ast.unparse(target.value.value) == dut_receiver):
                continue
            try:
                literal = ast.literal_eval(assignment.value)
            except (ValueError, TypeError, SyntaxError):
                driven.add(target.value.attr)
            else:
                if bool(literal):
                    driven.add(target.value.attr)
    return driven


def _owned_responder_drive_signals(trees, reachable):
    """Follow explicitly started methods of imported, generated responder classes."""
    from multigent.verifier_tool.orchestration.source_origin import ImportedAPIs

    classes = {
        f"{path.removesuffix('.py').replace('/', '.')}.{node.name}": node
        for path, tree in trees.items() for node in tree.body
        if isinstance(node, ast.ClassDef) and not (node.bases or node.keywords or node.decorator_list)
    }
    driven: set[str] = set()
    if not classes:
        return driven
    for tree in trees.values():
        origins = ImportedAPIs(tree)
        for function in tree.body:
            if not (isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and function.name in reachable):
                continue
            for call in ast.walk(function):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and isinstance(call.func.value, ast.Name)):
                    continue
                owner = origins.parents.get(call)
                while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    owner = origins.parents.get(owner)
                if owner is not function:
                    continue
                parent = origins.parents.get(call)
                if not (isinstance(parent, ast.Await) or isinstance(parent, ast.Call)
                        and parent.args == [call] and not parent.keywords
                        and origins.resolve(parent.func, parent) == "cocotb.start_soon"):
                    continue
                constructor = Flow(function, call.lineno).single_definition(call.func.value.id)
                if not isinstance(constructor, ast.Call):
                    continue
                responder = classes.get(origins.resolve(constructor.func, constructor))
                if responder is None:
                    continue
                methods = {
                    node.name: node for node in responder.body
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.decorator_list
                }
                init, method = methods.get("__init__"), methods.get(call.func.attr)
                if not (isinstance(init, ast.FunctionDef) and isinstance(method, ast.AsyncFunctionDef)
                        and method.args.args and len(init.args.args) >= 2):
                    continue
                receiver, formal = (arg.arg for arg in init.args.args[:2])
                actual = constructor.args[0] if constructor.args else next(
                    (keyword.value for keyword in constructor.keywords if keyword.arg == formal), None
                )
                if not (isinstance(actual, ast.Name) and actual.id == "dut"):
                    continue
                for binding in init.body:
                    if not (isinstance(binding, ast.Assign) and len(binding.targets) == 1
                            and isinstance(binding.value, ast.Name) and binding.value.id == formal):
                        continue
                    target = binding.targets[0]
                    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == receiver:
                        dut_receiver = f"{method.args.args[0].arg}.{target.attr}"
                        driven.update(_active_drive_signals(method, dut_receiver))
    return driven


def _protocol_completion_drive_errors(
    sources: Mapping[str, str],
    interface: Mapping[str, Any],
    component: Mapping[str, Any],
) -> list[str]:
    """Reject monitored DUT-output transactions whose completion cannot occur.

    A contract-local destination transaction can be observed without being
    testbench-driven, but its ACK/ERR-style completion inputs still need an
    active responder. Merely initializing every such input to zero produces a
    test that deterministically waits forever.
    """

    if str(component.get("id", "")) != "protocol.monitor.contract_event_trace":
        return []
    from multigent.verifier_tool.pool.role_pool.protocol_semantics import (
        compile_protocol_semantics,
        expression_signals,
    )

    profiles = {
        str(profile.get("name", "")): profile
        for profile in compile_protocol_semantics(interface).get("profiles", [])
        if isinstance(profile, Mapping)
    }
    signal_directions = {
        str(signal.get("name", "")): str(signal.get("direction", ""))
        for signal in interface.get("signals", [])
        if isinstance(signal, Mapping)
    }
    channel_directions = {
        str(channel.get("name", "")): str(channel.get("direction", ""))
        for channel in interface.get("channels", [])
        if isinstance(channel, Mapping)
    }

    reachable = _reachable_test_symbols(sources)
    trees: dict[str, ast.Module] = {}
    for path, content in sources.items():
        try:
            trees[path] = ast.parse(content)
        except SyntaxError:
            continue
    actively_driven = _owned_responder_drive_signals(trees, reachable)
    for tree in trees.values():
        for function in tree.body:
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)) and function.name in reachable:
                actively_driven.update(_active_drive_signals(function, "dut"))

    errors: list[str] = []
    for binding in component.get("runtime_bindings", []):
        if not isinstance(binding, Mapping):
            continue
        profile_name = str(binding.get("profile_name", ""))
        transaction_name = str(binding.get("transaction_name", ""))
        profile = profiles.get(profile_name, {})
        transaction = next(
            (
                item
                for item in profile.get("transactions", [])
                if str(item.get("name", "")) == transaction_name
            ),
            None,
        )
        if not isinstance(transaction, Mapping):
            continue
        if channel_directions.get(str(transaction.get("channel", ""))) != "output":
            continue
        completed = transaction.get("completed")
        if not isinstance(completed, Mapping):
            continue
        completion_inputs = {
            name
            for name in expression_signals(completed)
            if signal_directions.get(name) == "input"
        }
        if completion_inputs and not (completion_inputs & actively_driven):
            errors.append(
                f"component 'protocol.monitor.contract_event_trace' binding "
                f"{profile_name!r}/{transaction_name!r} has no reachable responder "
                f"that can assert completion input(s) {sorted(completion_inputs)}; "
                "zero-only initialization cannot complete the transaction"
            )
    return errors


def _temporal_observer_overlaps_stimulus(
    sources: Mapping[str, str],
    coverage_symbol: str,
    stimulus_symbol: str,
) -> bool:
    """Require a DUT-observing monitor to start before its directed stimulus."""

    coverage_calls = _extension_symbol_calls(sources, coverage_symbol)
    stimulus_calls = _extension_symbol_calls(sources, stimulus_symbol)
    for coverage_call, function, parents in coverage_calls:
        if not _call_is_started_concurrently(coverage_call, parents):
            continue
        coverage_line = getattr(coverage_call, "lineno", 0)
        if any(
            getattr(other_function, "name", None) == getattr(function, "name", None)
            and coverage_line < getattr(stimulus_call, "lineno", 0)
            for stimulus_call, other_function, _ in stimulus_calls
        ):
            return True
    return False


def _undefined_module_decorator_roots(
    sources: Mapping[str, str],
) -> list[tuple[str, str, str]]:
    """Find decorators evaluated before their module root name is defined."""

    builtins = {"classmethod", "property", "staticmethod"}
    failures: set[tuple[str, str, str]] = set()
    for path, content in sources.items():
        try:
            tree = ast.parse(content, filename=path)
        except SyntaxError:
            continue
        defined = set(builtins)
        for statement in tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for decorator in statement.decorator_list:
                    name = _decorator_name(decorator)
                    root = name.split(".", 1)[0]
                    if root and root not in defined:
                        failures.add((path, statement.name, root))
                defined.add(statement.name)
            elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                for alias in statement.names:
                    defined.add(alias.asname or alias.name.split(".", 1)[0])
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        defined.add(target.id)
    return sorted(failures)


def _temporal_output_has_activation_path(
    request: Mapping[str, Any],
    interface: Mapping[str, Any] | None,
    sources: Mapping[str, str],
    stimulus_symbol: str,
) -> bool:
    """Reject output-channel tests that never start work capable of producing VALID."""

    if interface is None or request.get("target", {}).get("scope") != "channel":
        return True
    target = str(request.get("target", {}).get("name", ""))
    channel = next(
        (
            item for item in interface.get("channels", [])
            if isinstance(item, Mapping) and str(item.get("name", "")) == target
        ),
        None,
    )
    if not isinstance(channel, Mapping) or channel.get("direction") != "output":
        return True

    stimulus_calls = _extension_symbol_calls(sources, stimulus_symbol)
    relevant_functions = {
        function.name
        for _, function, _ in stimulus_calls
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    relevant_functions.add(stimulus_symbol)
    called: set[str] = set()
    driven_inputs: set[str] = set()
    input_signals = {
        str(item.get("name", ""))
        for item in interface.get("signals", [])
        if isinstance(item, Mapping)
        and item.get("direction") == "input"
        and item.get("role") not in {"clock", "reset"}
        and str(item.get("channel", "")) != target
    }
    for content in sources.values():
        try:
            tree = ast.parse(content)
        except SyntaxError:
            continue
        for function in tree.body:
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if function.name not in relevant_functions:
                continue
            called.update(_called_symbol_names(function))
            for child in ast.walk(function):
                if not isinstance(child, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    continue
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                for assigned in targets:
                    if not (
                        isinstance(assigned, ast.Attribute)
                        and assigned.attr == "value"
                        and isinstance(assigned.value, ast.Attribute)
                        and isinstance(assigned.value.value, ast.Name)
                        and assigned.value.value.id == "dut"
                    ):
                        continue
                    driven_inputs.add(assigned.value.attr)
    campaign_markers = {
        "execute_checked_ready_valid_job",
        "run_code_owned_verification_campaign",
        "_contract_run_code_owned_verification_campaign",
        "_contract_automatic_verification_campaign",
        "drive_accepted_command",
        "drive_protocol_transfers",
        "_contract_drive_protocol_transfers",
        "execute_axi4_memory_job",
    }
    return bool((called & campaign_markers) or (driven_inputs & input_signals))


def _temporal_test_starts_clock_or_campaign(
    sources: Mapping[str, str], stimulus_symbol: str,
) -> bool:
    """Require a reachable extension call graph to provide a running clock."""

    campaign_markers = {
        "run_code_owned_verification_campaign",
        "_contract_run_code_owned_verification_campaign",
        "_contract_automatic_verification_campaign",
    }
    definitions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    roots: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for path, content in sources.items():
        try:
            tree = ast.parse(content)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                definitions.setdefault(node.name, []).append(node)

                if path.startswith("tests/") and (
                    node.name.startswith("test_")
                    or any(_decorator_name(d).rsplit(".", 1)[-1] == "test" for d in node.decorator_list)
                ):
                    roots.append(node)

    def reaches_clock_or_campaign(root: ast.AST) -> bool:
        pending = [root]
        seen: set[int] = set()
        while pending:
            function = pending.pop()
            if id(function) in seen:
                continue
            seen.add(id(function))
            called = _called_symbol_names(function)
            if called & campaign_markers:
                return True
            if "Clock" in called and "start_soon" in called:
                return True
            for name in called:
                pending.extend(definitions.get(name, []))
        return False

    def reaches_stimulus(root: ast.AST) -> bool:
        pending, seen = [root], set()
        while pending:
            function = pending.pop()
            if id(function) in seen:
                continue
            seen.add(id(function))
            called = _called_symbol_names(function)
            if stimulus_symbol in called:
                return True
            for name in called:
                pending.extend(definitions.get(name, []))
        return False

    # The owning test may start Clock before delegating stimulus through a
    # shared helper. Search from that test; a Clock in an unrelated test cannot
    # satisfy this execution path.
    for function in roots:
        if reaches_stimulus(function) and reaches_clock_or_campaign(function):
            return True
    return False


def _is_literal_expression(node: ast.AST) -> bool:
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError):
        return False
    return True


def _function_directly_observes_dut(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    argument_names = {
        argument.arg
        for argument in (
            node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        )
    }
    if "dut" not in argument_names:
        return False
    return any(
        isinstance(child, ast.Attribute)
        and isinstance(child.value, ast.Name)
        and child.value.id == "dut"
        for child in ast.walk(node)
    )


def _extension_symbol_calls(
    sources: Mapping[str, str], symbol: str,
) -> list[tuple[ast.Call, ast.AST, dict[ast.AST, ast.AST]]]:
    """Return calls to ``symbol`` below reachable test/helper functions."""

    reachable = _reachable_test_symbols(sources)
    result: list[tuple[ast.Call, ast.AST, dict[ast.AST, ast.AST]]] = []
    for content in sources.values():
        try:
            tree = ast.parse(content)
        except SyntaxError:
            continue
        parents = {
            child: parent
            for parent in ast.walk(tree)
            for child in ast.iter_child_nodes(parent)
        }
        for function in tree.body:
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if function.name not in reachable:
                continue
            for child in ast.walk(function):
                if not isinstance(child, ast.Call):
                    continue
                called = (
                    child.func.id if isinstance(child.func, ast.Name)
                    else child.func.attr if isinstance(child.func, ast.Attribute)
                    else ""
                )
                if called == symbol:
                    result.append((child, function, parents))
    return result


def _call_result_is_consumed(
    call: ast.Call,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    parents: Mapping[ast.AST, ast.AST],
    *,
    require_assertion: bool,
) -> bool:
    if require_assertion:
        return any(
            required_decision(test, call, Flow(function, assertion.lineno))
            for test, assertion in _positive_assertion_checks(function)
        )
    parent = parents.get(call)
    if isinstance(parent, ast.Await):
        parent = parents.get(parent)
    # A direct boolean assertion often spells out the expected decision:
    # assert checker(trace) is True. Compare/BoolOp/Not are expression nodes
    # between the call and Assert, not an ignored return value. Do not accept
    # always-truthy containers or merely putting the result in assert's message.
    while isinstance(parent, (ast.Compare, ast.BoolOp, ast.UnaryOp)):
        if isinstance(parent, ast.BoolOp) and isinstance(parent.op, ast.Or):
            # A dynamic alternative can waive a false checker just as a
            # literal True can. Require the check as a conjunct, not a fallback.
            return False
        if isinstance(parent, ast.UnaryOp) and not isinstance(parent.op, ast.Not):
            return False
        if isinstance(parent, ast.Compare) and not (
            len(parent.ops) == 1 and isinstance(parent.ops[0], (ast.Is, ast.Eq))
            and len(parent.comparators) == 1
            and isinstance(parent.comparators[0], ast.Constant)
            and parent.comparators[0].value is True
            and any(child is call for child in ast.walk(parent.left))
        ):
            # 'is not None' and comparisons against numeric thresholds need
            # not enforce a boolean decision. Support the exact True shape.
            return False
        parent = parents.get(parent)
    if isinstance(parent, ast.Assert):
        return any(child is call for child in ast.walk(parent.test))
    if isinstance(parent, (ast.Return, ast.If, ast.While)):
        return True
    if isinstance(parent, (ast.Assign, ast.AnnAssign)):
        target = parent.targets[0] if isinstance(parent, ast.Assign) else parent.target
        target_names = {
            descendant.id
            for descendant in ast.walk(target)
            if isinstance(descendant, ast.Name)
        }
        if not target_names:
            return not require_assertion
        if not require_assertion:
            return True
        return any(
            isinstance(node, ast.Assert)
            and any(
                isinstance(descendant, ast.Name) and descendant.id in target_names
                for descendant in ast.walk(node.test)
            )
            for node in ast.walk(function)
        )
    return not isinstance(parent, ast.Expr) and not require_assertion


def _assigned_expression_before(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    name: str,
    before_line: int,
) -> ast.AST | None:
    """Return the latest visible assignment used to derive a call argument."""

    candidates: list[tuple[int, ast.AST]] = []
    for node in ast.walk(function):
        line = getattr(node, "lineno", -1)
        if line < 0 or line >= before_line:
            continue
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        elif isinstance(node, ast.NamedExpr):
            targets, value = [node.target], node.value
        else:
            continue
        if any(
            isinstance(descendant, ast.Name) and descendant.id == name
            for target in targets
            for descendant in ast.walk(target)
        ):
            candidates.append((line, value))
    return max(candidates, default=(-1, None), key=lambda item: item[0])[1]


@dataclass(frozen=True)
class _ArgumentOrigin:
    expression: ast.AST
    function: ast.FunctionDef | ast.AsyncFunctionDef
    before_line: int
    bindings: Mapping[str, "_ArgumentOrigin"] | None = None


def _expanded_keyword_mapping(expression, function, source_functions, before_line,
                              bindings=None, seen=frozenset()):
    """Expand finite dictionaries/unique helper returns without executing code.

    Preserve the origin of each field: one real observation must not bless a
    fabricated sibling. Mutated mappings, ambiguous helpers and cycles fail closed.
    """
    if len(seen) >= 24:
        return None
    key = (id(function), id(expression))
    if key in seen:
        return None
    seen = seen | {key}
    if isinstance(expression, ast.Await):
        return _expanded_keyword_mapping(expression.value, function, source_functions, before_line, bindings, seen)
    if isinstance(expression, ast.Name):
        flow = Flow(function, before_line)
        if expression.id in flow.mutated:
            return None
        value = flow.single_definition(expression.id)
        if value is not None:
            return _expanded_keyword_mapping(value, function, source_functions,
                getattr(value, 'lineno', before_line), bindings, seen)
        if expression.id in (bindings or {}):
            origin = bindings[expression.id]
            return _expanded_keyword_mapping(origin.expression, origin.function,
                source_functions, origin.before_line, origin.bindings, seen)
        return None
    if isinstance(expression, ast.Dict):
        result = {}
        for key_node, value in zip(expression.keys, expression.values):
            if key_node is None:
                expanded = _expanded_keyword_mapping(value, function, source_functions, before_line, bindings, seen)
                if expanded is None:
                    return None
                result.update(expanded)
            elif isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                result[key_node.value] = _ArgumentOrigin(value, function, before_line, bindings)
            else:
                return None
        return result
    if isinstance(expression, ast.Call) and isinstance(expression.func, ast.Name):
        helpers = {id(helper): helper for by_name in source_functions.values()
                   for name, helper in by_name.items() if name == expression.func.id}
        if len(helpers) != 1:
            return None
        helper = next(iter(helpers.values()))
        if isinstance(helper, ast.AsyncFunctionDef) and not any(
            isinstance(item, ast.Await) and item.value is expression
            for item in ast.walk(function)
        ):
            return None
        returns = [item for item in ast.walk(helper) if isinstance(item, ast.Return)]
        if len(returns) != 1 or returns[0].value is None:
            return None
        parameters = [*helper.args.posonlyargs, *helper.args.args]
        supplied = {parameter.arg: _ArgumentOrigin(value, function, before_line, bindings)
                    for parameter, value in zip(parameters, expression.args)}
        for keyword in expression.keywords:
            if keyword.arg is None:
                expanded = _expanded_keyword_mapping(keyword.value, function, source_functions, before_line, bindings, seen)
                if expanded is None:
                    return None
                supplied.update(expanded)
            else:
                supplied[keyword.arg] = _ArgumentOrigin(keyword.value, function, before_line, bindings)
        return _expanded_keyword_mapping(returns[0].value, helper, source_functions,
            returns[0].lineno, supplied, seen)
    return None


def _expression_has_runtime_evidence(
    expression: ast.AST,
    *,
    containing_function: ast.FunctionDef | ast.AsyncFunctionDef,
    source_functions: Mapping[
        str, Mapping[str, ast.FunctionDef | ast.AsyncFunctionDef]
    ],
    before_line: int,
    seen_names: frozenset[str] = frozenset(),
    parameter_bindings: Mapping[str, _ArgumentOrigin] | None = None,
) -> bool:
    """Trace an argument back to DUT/simulator evidence instead of its name.

    Merely assigning a fabricated expected trace to ``trace`` or ``t0`` must not
    make it runtime evidence.  This lightweight provenance walk follows local
    assignments and helper calls far enough to distinguish those values from a
    monitor/driver result derived from ``dut``.
    """

    if _is_literal_expression(expression):
        return False
    if isinstance(expression, ast.Name):
        name_key = f"{id(containing_function)}:{expression.id}"
        if name_key in seen_names:
            return False
        assigned = _assigned_expression_before(
            containing_function, expression.id, before_line
        )
        if assigned is None and expression.id in (parameter_bindings or {}):
            origin = parameter_bindings[expression.id]
            return _expression_has_runtime_evidence(origin.expression,
                containing_function=origin.function, source_functions=source_functions,
                before_line=origin.before_line, seen_names=seen_names | {name_key},
                parameter_bindings=origin.bindings)
        if expression.id == "dut" and assigned is None:
            return True
        if assigned is None:
            return False
        return _expression_has_runtime_evidence(
            assigned,
            containing_function=containing_function,
            source_functions=source_functions,
            before_line=getattr(assigned, "lineno", before_line),
            seen_names=seen_names | {name_key},
            parameter_bindings=parameter_bindings,
        )
    if isinstance(expression, ast.Attribute):
        return _expression_has_runtime_evidence(
            expression.value,
            containing_function=containing_function,
            source_functions=source_functions,
            before_line=before_line,
            seen_names=seen_names,
            parameter_bindings=parameter_bindings,
        )
    if isinstance(expression, ast.Subscript):
        return _expression_has_runtime_evidence(
            expression.value,
            containing_function=containing_function,
            source_functions=source_functions,
            before_line=before_line,
            seen_names=seen_names,
            parameter_bindings=parameter_bindings,
        )
    if isinstance(expression, ast.Await):
        return _expression_has_runtime_evidence(
            expression.value,
            containing_function=containing_function,
            source_functions=source_functions,
            before_line=before_line,
            seen_names=seen_names,
            parameter_bindings=parameter_bindings,
        )
    if isinstance(expression, ast.Call):
        values = [*expression.args, *(item.value for item in expression.keywords)]
        if any(
            _expression_has_runtime_evidence(
                value,
                containing_function=containing_function,
                source_functions=source_functions,
                before_line=before_line,
                seen_names=seen_names,
                parameter_bindings=parameter_bindings,
            )
            for value in values
        ):
            return True
        called = (
            expression.func.id
            if isinstance(expression.func, ast.Name)
            else expression.func.attr
            if isinstance(expression.func, ast.Attribute)
            else ""
        )
        helpers = [
            node
            for by_name in source_functions.values()
            for name, node in by_name.items()
            if name == called
        ]
        return any(_function_directly_observes_dut(helper) for helper in helpers)
    return any(
        _expression_has_runtime_evidence(
            child,
            containing_function=containing_function,
            source_functions=source_functions,
            before_line=before_line,
            seen_names=seen_names,
            parameter_bindings=parameter_bindings,
        )
        for child in ast.iter_child_nodes(expression)
    )


def _call_has_runtime_evidence(
    call: ast.Call,
    implementation: ast.FunctionDef | ast.AsyncFunctionDef,
    declared_parameters: set[str],
    containing_function: ast.FunctionDef | ast.AsyncFunctionDef,
    source_functions: Mapping[
        str, Mapping[str, ast.FunctionDef | ast.AsyncFunctionDef]
    ],
) -> tuple[bool, list[str]]:
    """Require observed arguments, not fabricated literals, at a runtime call."""

    non_runtime_observations: list[str] = []
    dynamic = _function_directly_observes_dut(implementation)
    formal_names = [
        argument.arg
        for argument in (
            implementation.args.posonlyargs
            + implementation.args.args
            + implementation.args.kwonlyargs
        )
    ]
    for index, argument in enumerate(call.args):
        formal = formal_names[index] if index < len(formal_names) else ""
        if formal in declared_parameters:
            continue
        if _expression_has_runtime_evidence(
            argument,
            containing_function=containing_function,
            source_functions=source_functions,
            before_line=getattr(call, "lineno", 10**9),
        ):
            dynamic = True
        else:
            non_runtime_observations.append(formal or f"positional[{index}]")
    for keyword in call.keywords:
        if keyword.arg is None:
            expanded = _expanded_keyword_mapping(keyword.value, containing_function,
                source_functions, getattr(call, 'lineno', 10**9))
            if expanded is None:
                non_runtime_observations.append('**unresolved_mapping')
                continue
            for name, origin in expanded.items():
                if name in declared_parameters:
                    continue
                if name == 'dut':
                    dynamic = dynamic or _function_directly_observes_dut(implementation)
                elif _expression_has_runtime_evidence(origin.expression,
                        containing_function=origin.function, source_functions=source_functions,
                        before_line=origin.before_line, parameter_bindings=origin.bindings):
                    dynamic = True
                else:
                    non_runtime_observations.append(name)
            continue
        if keyword.arg in declared_parameters:
            continue
        if keyword.arg == "dut":
            # Passing the handle is evidence only if the implementation actually
            # reads a DUT attribute; accepting and ignoring ``dut`` is not enough.
            dynamic = dynamic or _function_directly_observes_dut(implementation)
            continue
        if _expression_has_runtime_evidence(
            keyword.value,
            containing_function=containing_function,
            source_functions=source_functions,
            before_line=getattr(call, "lineno", 10**9),
        ):
            dynamic = True
        else:
            non_runtime_observations.append(keyword.arg)
    return dynamic, non_runtime_observations


def _called_symbol_names(node: ast.AST) -> set[str]:
    """Return statically visible function names called below ``node``."""

    result: set[str] = set()
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        if isinstance(child.func, ast.Name):
            result.add(child.func.id)
        elif isinstance(child.func, ast.Attribute):
            result.add(child.func.attr)
    return result


def _decorator_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        return _decorator_name(node.func)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _decorator_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _reachable_test_symbols(sources: Mapping[str, str]) -> set[str]:
    """Approximate symbols reachable from generated test entry points.

    Extension implementations must not merely exist in a response file.  This
    lightweight call-graph gate starts at cocotb/pytest-style test functions in
    ``tests/*.py`` and follows direct or module-qualified calls by symbol name.
    Runtime execution remains the final authority, but this catches the common
    dead-code failure before simulation.
    """

    functions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    roots: set[str] = set()
    for path, content in sources.items():
        try:
            tree = ast.parse(content, filename=path)
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            functions.setdefault(node.name, []).append(node)
            if not path.startswith("tests/"):
                continue
            decorators = {_decorator_name(item) for item in node.decorator_list}
            if node.name.startswith("test_") or any(
                name == "test" or name.endswith(".test") for name in decorators
            ):
                roots.add(node.name)

    reachable = set(roots)
    pending = list(roots)
    while pending:
        current = pending.pop()
        for function in functions.get(current, []):
            for called in _called_symbol_names(function):
                if called in reachable:
                    continue
                reachable.add(called)
                if called in functions:
                    pending.append(called)
    return reachable


def _trusted_component_delegations(sources: Mapping[str, str], declared: set[str]) -> set[str]:
    """Recognize only tested catalog composites, never a generated claim."""
    from multigent.verifier_tool.components.registry import load_component_catalog, component_call_contract
    from multigent.verifier_tool.components.interfaces import ABI_DELEGATED_COMPONENTS

    reachable = _reachable_test_symbols(sources)
    result: set[str] = set()
    for spec in load_component_catalog():
        delegates = ABI_DELEGATED_COMPONENTS.get(spec.abi, ())
        if not delegates or spec.id not in declared or spec.symbol_name not in reachable:
            continue
        calls = _extension_symbol_calls(sources, spec.symbol_name)
        if not calls or any(not isinstance(call.func, ast.Name) for call, _, _ in calls):
            # An unrelated object's method with the same suffix is not this
            # imported composite, even if its argument list happens to match.
            continue
        imported, shadowed = False, False
        for source in sources.values():
            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name == "*":
                            shadowed = True
                        if (alias.asname or alias.name) == spec.symbol_name:
                            if node in tree.body and node.module in {spec.module_name, "multigent.verifier_tool"} and alias.name == spec.symbol_name:
                                imported = True
                            else:
                                shadowed = True
                elif isinstance(node, ast.Import):
                    if any((alias.asname or alias.name.split('.')[0]) == spec.symbol_name for alias in node.names):
                        shadowed = True
                elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and node.id == spec.symbol_name:
                    shadowed = True
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == spec.symbol_name:
                    shadowed = True
                elif isinstance(node, ast.arg) and node.arg == spec.symbol_name:
                    shadowed = True
        component = {**spec.as_dict(), "call_contract": component_call_contract(spec)}
        if imported and not shadowed and not _component_invocation_errors(sources, component):
            result.update(delegates)
    return result


def _known_component_signature_errors(sources: Mapping[str, str]) -> list[str]:
    """Check imported helper signatures even when reuse metadata omits them.

    Semantic ownership checks still run separately; no generated code executes.
    This closes a TypeError-level false approval for an undeclared helper call.
    """
    from multigent.verifier_tool.components.registry import load_component_catalog, component_call_contract
    errors = []
    parsed_sources = {}
    for path, content in sources.items():
        try:
            tree = ast.parse(content)
        except SyntaxError:
            continue
        imports = [(statement.module, alias.name, alias.asname or alias.name)
                   for statement in tree.body if isinstance(statement, ast.ImportFrom)
                   for alias in statement.names]
        shadowed = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        shadowed.update(n.arg for n in ast.walk(tree) if isinstance(n, ast.arg))
        shadowed.update(n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
        called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        parsed_sources[path] = tree, imports, shadowed, called
    for spec in load_component_catalog():
        rewritten = dict(sources)
        seen = False
        for path, (tree, imports, shadowed, called) in parsed_sources.items():
            aliases = {alias for module, name, alias in imports
                       if name == spec.symbol_name and module in {spec.module_name, "multigent.verifier_tool"}
                       and alias not in shadowed and alias in called}
            if not aliases:
                continue
            seen = True
            if aliases == {spec.symbol_name}:
                continue  # Exact spelling needs neither a tree copy nor unparse.

            class NormalizeCalls(ast.NodeTransformer):
                def visit_Call(self, node):
                    self.generic_visit(node)
                    if isinstance(node.func, ast.Name) and node.func.id in aliases:
                        node.func.id = spec.symbol_name
                    return node

            rewritten[path] = ast.unparse(NormalizeCalls().visit(deepcopy(tree)))
        if seen:
            call_contract = {**component_call_contract(spec), "semantic_constraints": {}}
            invocation_errors = _component_invocation_errors(rewritten, {
                "id": "api." + spec.id, "entrypoint": spec.entrypoint, "call_contract": call_contract,
            })
            errors.extend(error + "; expected signature: " + str(call_contract.get("signature", spec.entrypoint))
                          + "; invocation: " + str(call_contract.get("invocation_template", spec.symbol_name))
                          for error in invocation_errors)
    return sorted(set(errors))


def validate_verifier_extension_bundles(
    architecture: Mapping[str, Any],
    bundles: object,
    *,
    source_files: Sequence[Mapping[str, Any]] = (),
    interface: Mapping[str, Any] | None = None,
    require_runtime_evidence: bool = False,
    review_notes: list[str] | None = None,
) -> list[str]:
    """Require exactly one normalized implementation bundle per request.

    This is an authoring/traceability gate only.  It intentionally performs no
    mutation qualification and never promotes a bundle into a pool.
    """

    try:
        requests = extension_requests(architecture)
    except FeatureExtensionError as exc:
        return [str(exc)]
    if bundles is None:
        bundles = []
    if not isinstance(bundles, list):
        return ["feature_extensions must be a list"]
    request_by_id = {str(item["id"]): item for item in requests}
    resolved_reuse_by_request: dict[str, Mapping[str, Any]] = {}
    resolved_components_by_request: dict[str, Mapping[str, Any]] = {}
    if interface is not None:
        from multigent.verifier_tool.contract_review import resolve_extension_reuse
        from multigent.verifier_tool.components import resolve_extension_components

        try:
            resolved_reuse = resolve_extension_reuse(architecture, interface)
            resolved_components = resolve_extension_components(architecture, interface)
        except (ValueError, AssertionError, KeyError, TypeError) as exc:
            return [f"deterministic extension reuse resolution failed: {exc}"]
        resolved_reuse_by_request = {
            str(item.get("request_id", "")): item
            for item in resolved_reuse.get("entries", [])
            if isinstance(item, Mapping)
        }
        resolved_components_by_request = {
            str(item.get("request_id", "")): item
            for item in resolved_components.get("entries", [])
            if isinstance(item, Mapping)
        }
    errors: list[str] = []
    bundle_by_request: dict[str, Mapping[str, Any]] = {}
    bundle_ids: set[str] = set()
    schema = _load_schema(BUNDLE_SCHEMA_PATH)
    for index, item in enumerate(bundles):
        errors.extend(_errors(item, schema, f"feature_extensions[{index}]"))
        if not isinstance(item, Mapping):
            continue
        request_id = str(item.get("request_id", ""))
        identity = str(item.get("id", ""))
        if request_id in bundle_by_request:
            errors.append(f"feature_extensions[{index}].request_id duplicates {request_id!r}")
        bundle_by_request[request_id] = item
        if identity in bundle_ids:
            errors.append(f"feature_extensions[{index}].id duplicates {identity!r}")
        bundle_ids.add(identity)
        request = request_by_id.get(request_id)
        if request is None:
            errors.append(f"feature_extensions[{index}] answers unknown request {request_id!r}")
            continue
        for field in ("domain", "feature_name", "target"):
            if item.get(field) != request.get(field):
                errors.append(
                    f"feature_extensions[{index}].{field} must exactly preserve request {request_id!r}"
                )
        observation_names = {
            str(observation.get("name", ""))
            for observation in request.get("required_observations", [])
            if isinstance(observation, Mapping)
        }
        missing_bindings = sorted(observation_names - set(item.get("bindings", {})))
        if missing_bindings:
            errors.append(
                f"feature_extensions[{index}].bindings omits required observation(s) "
                f"{missing_bindings}"
            )
        missing_reuse = sorted(
            set(map(str, request.get("related_builtin_features", [])))
            - set(map(str, item.get("reuse", {}).get("based_on_features", [])))
        )
        if missing_reuse:
            errors.append(
                f"feature_extensions[{index}].reuse.based_on_features omits "
                f"Architect reference(s) {missing_reuse}"
            )
        resolved_entry = resolved_reuse_by_request.get(request_id, {})
        resolved_feature_ids = set(
            map(str, resolved_entry.get("preserved_feature_ids", []))
        )
        missing_resolved_reuse = sorted(
            resolved_feature_ids
            - set(map(str, item.get("reuse", {}).get("based_on_features", [])))
        )
        if missing_resolved_reuse:
            errors.append(
                f"feature_extensions[{index}].reuse.based_on_features omits "
                f"deterministically resolved tool-owned feature(s) "
                f"{missing_resolved_reuse}"
            )
        for branch in ("coverage", "stimulus"):
            names = [str(entry.get("name", "")) for entry in item.get(branch, {}).get("bins" if branch == "coverage" else "scenarios", []) if isinstance(entry, Mapping)]
            if len(names) != len(set(names)):
                errors.append(f"feature_extensions[{index}].{branch} names must be unique")
    missing = sorted(set(request_by_id) - set(bundle_by_request))
    if missing:
        errors.append(f"Verifier omitted feature extension request(s) {missing}")

    sources: dict[str, str] = {}
    for item in source_files:
        if not isinstance(item, Mapping):
            continue
        path = str(item.get("path", ""))
        content = str(item.get("content", ""))
        sources[path] = content
        if "/" not in path:
            owner = "tests" if "categories" in item else "reference"
            sources[f"{owner}/{path}"] = content
    if require_runtime_evidence:
        for path, function, root in _undefined_module_decorator_roots(sources):
            errors.append(
                f"{path}: test/function {function!r} uses decorator root {root!r} "
                "before that name is imported or defined; the module would fail "
                "during test discovery"
            )
    source_symbols = _python_symbols(sources)
    source_values = _python_module_values(sources)
    source_functions = _python_function_nodes(sources)
    from multigent.verifier_tool.components.local import validate_local_component_sources, ComponentExtensionError
    try:
        local_replacements = {item['replaces']: item for item in validate_local_component_sources(sources)
                              if item.get('replaces')}
    except ComponentExtensionError as exc:
        errors.append(f'Invalid local component wiring: {exc}')
        local_replacements = {}
    if require_runtime_evidence:
        errors.extend(_known_component_signature_errors(sources))
    reachable_test_symbols = _reachable_test_symbols(sources)
    coverage_owners: dict[str, set[str]] = {}
    for bundle in bundles:
        if isinstance(bundle, Mapping):
            implementation = bundle.get('coverage', {}).get('implementation', {})
            name = str(implementation.get('symbol', ''))
            if name:
                coverage_owners.setdefault(name, set()).add(str(bundle.get('request_id', '')))
    for index, item in enumerate(bundles):
        if not isinstance(item, Mapping):
            continue
        request = request_by_id.get(str(item.get("request_id", "")), {})
        component_resolution = resolved_components_by_request.get(
            str(item.get("request_id", "")), {}
        )
        if require_runtime_evidence and component_resolution:
            explicitly_required_ids = set(
                map(
                    str,
                    component_resolution.get("required_reuse_component_ids", []),
                )
            )
            required_components = {
                str(component.get("id", "")): component
                for component in component_resolution.get("automatic_reuse", [])
                if (
                    isinstance(component, Mapping)
                    and component.get("id") in explicitly_required_ids
                )
            }
            declared_helpers = set(
                map(str, item.get("reuse", {}).get("helpers", []))
            )
            delegated_ids = _trusted_component_delegations(sources, declared_helpers)
            missing_component_ids = sorted(
                set(required_components) - declared_helpers - delegated_ids - set(local_replacements)
            )
            if missing_component_ids:
                errors.append(
                    f"feature_extensions[{index}].reuse.helpers omits "
                    f"deterministically selected component(s) {missing_component_ids}; "
                    "reuse those exact catalog IDs and implement only the residual"
                )
            for component_id in sorted(set(required_components) & declared_helpers):
                if component_id in local_replacements:
                    continue  # Explicit same-role implementation, not claimed builtin reuse.
                if component_id in delegated_ids:
                    continue
                component = required_components[component_id]
                entrypoint = str(component.get("entrypoint", ""))
                symbol = entrypoint.rsplit(":", 1)[-1]
                if symbol and symbol not in reachable_test_symbols:
                    errors.append(
                        f"feature_extensions[{index}] claims reusable component "
                        f"{component_id!r}, but entrypoint symbol {symbol!r} is not "
                        "reachable from a generated tests/*.py test entry point"
                    )
                elif symbol:
                    errors.extend(
                        f"feature_extensions[{index}] {message}"
                        for message in _component_invocation_errors(
                            sources, component, interface
                        )
                    )
                    if interface is not None:
                        errors.extend(
                            f"feature_extensions[{index}] {message}"
                            for message in _protocol_completion_drive_errors(
                                sources, interface, component
                            )
                        )
            # Optional claimed reuse still has a normative ABI. It must not
            # escape call validation merely because exact resolution required
            # a different component type/direction (e.g. a sink used to retire
            # the job of an input-channel extension).
            from multigent.verifier_tool.components.registry import load_component_catalog, component_call_contract
            for spec in load_component_catalog():
                if spec.id in declared_helpers and spec.id not in required_components and spec.id not in local_replacements:
                    errors.extend(
                        f"feature_extensions[{index}] {message}"
                        for message in _component_invocation_errors(
                            sources, {**spec.as_dict(), "call_contract": component_call_contract(spec)}, interface
                        )
                    )
        temporal_request = _request_requires_temporal_evidence(request)
        stimulus_branch = item.get("stimulus", {})
        stimulus_implementation = (
            stimulus_branch.get("implementation", {})
            if isinstance(stimulus_branch, Mapping)
            else {}
        )
        stimulus_symbol = str(stimulus_implementation.get("symbol", ""))
        if (
            require_runtime_evidence
            and stimulus_symbol
            and not _temporal_output_has_activation_path(
                request, interface, sources, stimulus_symbol
            )
        ):
            errors.append(
                f"feature_extensions[{index}] output-channel scenario never "
                "starts a code-owned campaign/driver or drives non-target DUT inputs; "
                "READY-only activity cannot cause the DUT to produce VALID"
            )
        if (
            require_runtime_evidence
            and interface is not None
            and stimulus_symbol
            and stimulus_symbol in reachable_test_symbols
            and not _temporal_test_starts_clock_or_campaign(
                sources, stimulus_symbol
            )
        ):
            errors.append(
                f"feature_extensions[{index}] cocotb scenario does not "
                "start a Clock through its reachable call graph or invoke the "
                "code-owned campaign; an independent test that only awaits clock "
                "edges will hang"
            )
        verifier_symbols: list[tuple[str, str]] = []
        for branch_name in ("assertion", "coverage", "stimulus"):
            branch = item.get(branch_name, {})
            implementation = branch.get("implementation", {}) if isinstance(branch, Mapping) else {}
            if implementation.get("kind") not in {"verifier_python", "protocol_driver"}:
                continue
            path, symbol = str(implementation.get("file", "")), str(implementation.get("symbol", ""))
            if implementation.get("kind") in {"verifier_python", "protocol_driver"} and path and symbol:
                verifier_symbols.append((path, symbol))
            if not path or not symbol:
                errors.append(
                    f"feature_extensions[{index}].{branch_name} verifier code needs file and symbol"
                )
            elif path not in source_symbols:
                errors.append(
                    f"feature_extensions[{index}].{branch_name} references missing source file {path!r}"
                )
            elif symbol not in source_symbols[path]:
                if symbol in source_values.get(path, set()):
                    errors.append(
                        f"feature_extensions[{index}].{branch_name} symbol {symbol!r} "
                        f"in {path!r} is module-scope data, not an executable function; "
                        "define it with def/async def and call it from a reachable cocotb test"
                    )
                else:
                    errors.append(
                        f"feature_extensions[{index}].{branch_name} symbol {symbol!r} "
                        f"is not defined as a module-scope function in {path!r}; define "
                        "it with def/async def and call it from a reachable cocotb test"
                    )
            elif symbol not in reachable_test_symbols:
                errors.append(
                    f"feature_extensions[{index}].{branch_name} symbol {symbol!r} "
                    "is not reachable from a generated tests/*.py test entry point"
                )
            elif implementation.get("kind") in {"verifier_python", "protocol_driver"}:
                node = source_functions.get(path, {}).get(symbol)
                if node is not None and branch_name in {"assertion", "coverage"}:
                    tautologies = _tautological_equalities(node)
                    if tautologies:
                        errors.append(
                            f"feature_extensions[{index}].{branch_name} symbol {symbol!r} "
                            f"contains tautological self-equality at line(s) {tautologies}; "
                            "compare independent expected/observed values or distinct temporal samples"
                        )
                if node is not None and branch_name == "assertion" and not _assertion_has_observable_decision(node, source_functions.get(path, {})):
                    errors.append(
                        f"feature_extensions[{index}].assertion symbol {symbol!r} "
                        "has no observable decision; a no-op/return-None checker is invalid"
                    )
                elif node is not None and branch_name == "coverage" and not _coverage_is_data_dependent(
                        node, source_functions.get(path, {}),
                        frozenset(map(str, branch.get('parameters', {})))):
                    errors.append(
                        f"feature_extensions[{index}].coverage symbol {symbol!r} "
                        "has no statically recognized data-dependent sample; constant coverage is invalid, "
                        "but unrecognized dataflow also requires review"
                    )
                elif node is not None and branch_name == "stimulus" and not _stimulus_is_executable(node):
                    errors.append(
                        f"feature_extensions[{index}].stimulus symbol {symbol!r} "
                        "must be async and await executable stimulus work"
                    )
                if require_runtime_evidence and node is not None:
                    calls = _extension_symbol_calls(sources, symbol)
                    declared_parameters = set(
                        map(str, branch.get("parameters", {}))
                    ) if isinstance(branch, Mapping) else set()
                    if branch_name == "stimulus" and isinstance(branch, Mapping):
                        declared_parameters.update(
                            str(name)
                            for scenario in branch.get("scenarios", [])
                            if isinstance(scenario, Mapping)
                            for name in scenario.get("parameters", {})
                        )
                    unused_parameters = sorted(
                        parameter
                        for parameter in declared_parameters
                        if not _implementation_uses_parameter(node, parameter)
                    )
                    if unused_parameters:
                        errors.append(
                            f"feature_extensions[{index}].{branch_name} symbol {symbol!r} "
                            f"ignores declared parameter(s) {unused_parameters}; the executable "
                            "implementation must consume every behavior-shaping parameter"
                        )
                    if branch_name == "stimulus" and isinstance(branch, Mapping):
                        missing_scenarios = _unexercised_scenarios(
                            node,
                            calls,
                            [
                                scenario
                                for scenario in branch.get("scenarios", [])
                                if isinstance(scenario, Mapping)
                            ],
                            sources=sources,
                        )
                        if missing_scenarios:
                            errors.append(
                                f"feature_extensions[{index}].stimulus symbol {symbol!r} "
                                f"has no statically resolved call for declared scenario(s) {missing_scenarios} "
                                "with their exact parameter values; unresolved dynamic forwarding "
                                "is not proof that runtime execution is absent"
                            )
                    call_evidence = [
                        _call_has_runtime_evidence(
                            call,
                            node,
                            declared_parameters,
                            containing_function,
                            source_functions,
                        )
                        for call, containing_function, _ in calls
                    ]
                    if branch_name in {"assertion", "coverage"} and not any(
                        dynamic and not literals
                        for dynamic, literals in call_evidence
                    ):
                        literal_names = sorted({
                            name
                            for _, literals in call_evidence
                            for name in literals
                        })
                        errors.append(
                            f"feature_extensions[{index}].{branch_name} symbol {symbol!r} "
                            "is not called with simulator-derived evidence"
                            + (
                                f"; possible fabricated literal observation, unproven runtime "
                                f"value, or undeclared expectation/configuration parameter; "
                                f"unproven argument(s)={literal_names}. This static finding "
                                "alone does not decide which; declare independent knobs "
                                "in branch parameters, never relabel fabricated observations"
                                if literal_names else ""
                            )
                        )
                    if (
                        branch_name in {"assertion", "coverage"}
                        and temporal_request
                        and not _function_has_temporal_state(node, sources, frozenset(declared_parameters))
                        and not any(
                            _call_supplies_temporal_trace(call)
                            for call, _, _ in calls
                        )
                    ):
                        errors.append(
                            f"feature_extensions[{index}].{branch_name} symbol {symbol!r} "
                            "checks only one instantaneous snapshot for a temporal request; "
                            "consume a simulator-derived cycle trace/counter or implement a "
                            "stateful monitor"
                        )
                    if (
                        branch_name == "stimulus"
                        and temporal_request
                        # A temporal ordering requirement need not expose a
                        # tunable delay (e.g. accepted command -> poll -> read).
                        # Enforce declared scheduling configuration, but do not
                        # require inventing a parameter for a fixed sequence.
                        # Executable work and actual driving remain separate
                        # mandatory guards below.
                        and bool(_schedule_parameter_names(declared_parameters))
                        and not _temporal_stimulus_uses_schedule_parameter(
                            node, _schedule_parameter_names(declared_parameters)
                        )
                    ):
                        errors.append(
                            f"feature_extensions[{index}].stimulus symbol {symbol!r} "
                            "does not use a declared cycle/window parameter to shape "
                            "a multi-cycle schedule or reusable driver call"
                        )
                    if (
                        branch_name == "coverage"
                        and temporal_request
                        and isinstance(node, ast.AsyncFunctionDef)
                        and _function_directly_observes_dut(node)
                        and stimulus_symbol
                        and not _temporal_observer_overlaps_stimulus(
                            sources, symbol, stimulus_symbol
                        )
                    ):
                        errors.append(
                            f"feature_extensions[{index}].coverage symbol {symbol!r} "
                            "observes DUT cycles only after directed stimulus completes; "
                            "start the monitor concurrently before the stimulus so the "
                            "temporal event cannot be missed"
                        )
                    if branch_name == "assertion":
                        enforces_internally = any(
                            isinstance(child, (ast.Assert, ast.Raise))
                            for child in ast.walk(node)
                        )
                        enforced_at_call = any(
                            _call_result_is_consumed(
                                call,
                                function,
                                parents,
                                require_assertion=True,
                            )
                            for call, function, parents in calls
                        )
                        if not enforces_internally and not enforced_at_call:
                            errors.append(
                                f"feature_extensions[{index}].assertion symbol {symbol!r} "
                                "returns a decision that no generated test asserts"
                            )
                    elif branch_name == "coverage" and not any(
                        _call_result_is_consumed(
                            call,
                            function,
                            parents,
                            require_assertion=False,
                        )
                        for call, function, parents in calls
                    ):
                        errors.append(
                            f"feature_extensions[{index}].coverage symbol {symbol!r} "
                            "returns a sample that no generated test consumes"
                        )
                    elif branch_name == "coverage":
                        declared_bin_names = [
                            str(bin_spec.get("name", ""))
                            for bin_spec in branch.get("bins", [])
                            if isinstance(bin_spec, Mapping)
                        ]
                        missing_bin_logic = _coverage_handles_declared_bins(
                            node,
                            calls,
                            declared_bin_names,
                            source_functions,
                        )
                        if missing_bin_logic:
                            errors.append(
                                f"feature_extensions[{index}].coverage symbol {symbol!r} "
                                f"does not classify declared bin(s) {missing_bin_logic}; return "
                                "or record the exact bin names from observed runtime evidence"
                            )
                        if declared_bin_names and not _coverage_consumer_asserts_named_bin(
                            calls, declared_bin_names
                        ):
                            errors.append(
                                f"feature_extensions[{index}].coverage symbol {symbol!r} "
                                "has no reachable test assertion requiring a declared bin "
                                "from observed DUT evidence; type/shape checks alone cannot "
                                "earn coverage credit"
                            )
                        if (
                            temporal_request
                            and not _coverage_consumer_requires_temporal_trigger(node, calls, frozenset(declared_parameters))
                        ):
                            errors.append(
                                f"feature_extensions[{index}].coverage symbol {symbol!r} "
                                f"can earn declared temporal bin(s) {declared_bin_names} "
                                "without a reachable assertion "
                                "that the trigger/event was actually observed; empty or "
                                "idle traces must not pass vacuously"
                            )
                        unrecorded_calls = [
                            call
                            for call, function, parents in calls
                            if not _extension_coverage_call_is_recorded(
                                call,
                                function,
                                parents,
                                str(item.get("request_id", "")),
                                sources,
                                coverage_owners,
                            )
                        ]
                        if unrecorded_calls:
                            errors.append(
                                f"feature_extensions[{index}].coverage symbol {symbol!r} "
                                "returns observed bin names that are not passed to "
                                "_contract_record_extension_coverage(request_id, hits); "
                                "local assertions do not add extension bins to the shared "
                                "required coverage denominator"
                            )
                    elif branch_name == "stimulus" and not _stimulus_drives_or_delegates(node):
                        errors.append(
                            f"feature_extensions[{index}].stimulus symbol {symbol!r} "
                            "only waits; it must drive a DUT signal or await a reusable driver"
                        )
        if len(verifier_symbols) != len(set(verifier_symbols)):
            errors.append(
                f"feature_extensions[{index}] must use distinct Verifier Python symbols "
                "for assertion, coverage, and stimulus"
            )
    from multigent.verifier_tool.static_review import partition_static_findings, literal_only_return
    errors = partition_static_findings(errors, review_notes)
    # Reject only demonstrated constant stubs, not failed attempts to prove
    # arbitrary Python's dataflow. Helpers/callbacks remain semantic review work.
    for index, bundle in enumerate(bundles):
        if not isinstance(bundle, Mapping):
            continue
        for branch_name in ('assertion', 'coverage'):
            implementation = bundle.get(branch_name, {}).get('implementation', {})
            node = source_functions.get(str(implementation.get('file', '')), {}).get(str(implementation.get('symbol', '')))
            if node is not None and literal_only_return(node) is not None:
                errors.append(f"feature_extensions[{index}].{branch_name} is a provably constant implementation; implement an evidence-dependent property")
    return errors


def build_feature_extension_manifest(
    architecture: Mapping[str, Any],
    bundles: object,
    *,
    source_files: Sequence[Mapping[str, Any]] = (),
    interface: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Pair frozen requests with contract-local Verifier implementations.

    The result is intentionally inert: it is useful input to a future review or
    qualification stage, but it never mutates or promotes a pool entry.
    """

    review_notes: list[str] = []
    errors = validate_verifier_extension_bundles(
        architecture,
        bundles,
        source_files=source_files,
        interface=interface,
        require_runtime_evidence=True,
        review_notes=review_notes,
    )
    if errors:
        raise FeatureExtensionError("; ".join(errors))
    bundle_by_request = {
        str(item["request_id"]): deepcopy(dict(item))
        for item in bundles or []
        if isinstance(item, Mapping)
    }
    resolved_reuse = None
    resolved_components = None
    contract_local_components: list[dict[str, Any]] = []
    if interface is not None:
        from multigent.verifier_tool.contract_review import resolve_extension_reuse
        from multigent.verifier_tool.components import (
            build_contract_local_component_manifests,
            resolve_extension_components,
        )

        resolved_reuse = resolve_extension_reuse(architecture, interface)
        resolved_components = resolve_extension_components(architecture, interface)
        contract_local_components = build_contract_local_component_manifests(
            architecture,
            [item for item in bundles or [] if isinstance(item, Mapping)],
            interface,
        )
    reuse_by_request = {
        str(item.get("request_id", "")): item
        for item in (resolved_reuse or {}).get("entries", [])
        if isinstance(item, Mapping)
    }
    from multigent.verifier_tool.components.local import validate_local_component_sources
    registered_components = validate_local_component_sources({str(item['path']): str(item['content'])
        for item in source_files if isinstance(item, Mapping) and 'path' in item and 'content' in item})
    contract_local_components.extend({**item, 'scope': 'contract_local_only',
        'promotion': 'not_implemented'} for item in registered_components)
    return {
        "schema_version": 1,
        "status": "contract_local_only",
        "promotion": "not_implemented",
        "static_review_advisories": review_notes,
        **(
            {"resolved_tool_owned_reuse": resolved_reuse}
            if resolved_reuse is not None
            else {}
        ),
        **(
            {
                "resolved_components": resolved_components,
                "contract_local_components": contract_local_components,
            }
            if resolved_components is not None
            else {}
        ),
        "entries": [
            {
                "request": request,
                "implementation": bundle_by_request[str(request["id"])],
                **(
                    {"resolved_reuse": reuse_by_request[str(request["id"])]}
                    if str(request["id"]) in reuse_by_request
                    else {}
                ),
            }
            for request in extension_requests(architecture)
        ],
    }


def render_requested_extension_worklist(
    architecture: Mapping[str, Any],
    interface: Mapping[str, Any] | None = None,
    *,
    rag_enabled: bool = True,
    domains: Sequence[str] | None = None,
    retrieval_phase: str = "initial",
) -> str:
    """Render exact work items so the Verifier does not redo supported siblings."""

    requests = extension_requests(architecture)
    if not isinstance(rag_enabled, bool):
        raise ValueError("rag_enabled must be a boolean")
    if retrieval_phase not in {"initial", "repair"}:
        raise ValueError("Unknown retrieval phase")
    if domains is not None:
        if set(domains) - {"protocol", "lifecycle", "operation"}:
            raise ValueError("Unknown extension generation domain")
        requests = [r for r in requests if r["domain"] in domains]
    if not requests:
        return "No contract-local verification extensions were requested. Emit feature_extensions: []."
    from multigent.verifier_tool.extensions.retrieval import (
        retrieve_extension_analogues,
    )

    # OFF is a real retrieval ablation: don't load/index/query the corpus.
    # Exact reuse and component resolution below are intentionally unchanged.
    retrieval_architecture = {**architecture, "verification_extensions": requests}
    retrieved_by_request = (
        retrieve_extension_analogues(retrieval_architecture, interface)
        if rag_enabled and retrieval_phase == "initial" else {}
    )
    resolved_by_request: dict[str, Mapping[str, Any]] = {}
    components_by_request: dict[str, Mapping[str, Any]] = {}
    if interface is not None:
        from multigent.verifier_tool.contract_review import resolve_extension_reuse
        from multigent.verifier_tool.components import resolve_extension_components

        resolved = resolve_extension_reuse(architecture, interface)
        resolved_by_request = {
            str(item.get("request_id", "")): item
            for item in resolved.get("entries", [])
            if isinstance(item, Mapping)
        }
        resolved_components = resolve_extension_components(
            architecture, interface, references_per_type=2 if rag_enabled and retrieval_phase == "initial" else 0,
        )
        components_by_request = {
            str(item.get("request_id", "")): item
            for item in resolved_components.get("entries", [])
            if isinstance(item, Mapping)
        }
    work = []
    for request in requests:
        work.append(
            {
                "request_id": request["id"],
                "implement_only": {
                    "domain": request["domain"],
                    "feature_name": request["feature_name"],
                    "target": request["target"],
                    "semantics": request["semantics"],
                    "parameters": request.get("parameters", {}),
                    "required_observations": request["required_observations"],
                    **({"match": request["match"]} if request.get("match") else {}),
                    **(
                        {"contract_vocabulary": request["contract_vocabulary"]}
                        if request.get("contract_vocabulary")
                        else {}
                    ),
                },
                "preserve_tool_owned_siblings": True,
                "reuse_first": sorted(
                    set(map(str, request.get("related_builtin_features", [])))
                    | set(
                        map(
                            str,
                            resolved_by_request.get(str(request["id"]), {}).get(
                                "preserved_feature_ids", []
                            ),
                        )
                    )
                ),
                "retrieved_analogues": retrieved_by_request.get(
                    str(request["id"]), []
                ),
                "retrieval_rule": (
                    "Use these as implementation shapes only. Frozen request "
                    "semantics, observations, and parameters remain authoritative; "
                    "never fabricate an expected trace and call it DUT evidence."
                ),
                **(
                    {
                        "resolved_tool_owned_reuse": resolved_by_request[
                            str(request["id"])
                        ]
                    }
                    if str(request["id"]) in resolved_by_request
                    else {}
                ),
                **(
                    {
                        "component_resolution": components_by_request[
                            str(request["id"])
                        ]
                    }
                    if str(request["id"]) in components_by_request
                    else {}
                ),
                "required_bundle_branches": ["assertion", "coverage", "stimulus"],
                "required_coverage_obligation_id": (
                    f"extension.{request['id']}"
                ),
            }
        )
    return yaml.safe_dump(work, sort_keys=False, default_flow_style=False).rstrip()


def render_architect_extension_request_guide() -> str:
    """Tell Architect exactly what it may declare, without implementation work."""

    schema = yaml.safe_dump(extension_request_schema(), sort_keys=False).rstrip()
    return f"""CONTRACT-LOCAL VERIFICATION EXTENSION REQUESTS
==================================================
Use architecture_contract.verification_extensions only when required behavior is
not expressible by a closed verifier_tool pool. Emit [] when every feature is
supported. Architect owns only observable meaning, exact target, parameters, and
required observations. It must not invent checker code, coverage predicates, or
stimulus algorithms; those belong to Verifier.

Each unsupported feature gets one stable request. A lifecycle policy field can
refer to it as {{extension_request: <request id>}} and must list that exact field
in replaces_contract_paths. Do not replace supported sibling fields.

If the external contract genuinely needs a signal role or semantic class absent
from the Role Pool, put its complete candidate definition in contract_vocabulary.
This keeps the contract locally valid and lets Verifier implement only that
meaning. It is not added to the global pool.

When several local roles, semantic classes, or verification tags are needed,
declare them once in architecture_contract.verification_vocabulary. Reuse a
built-in tag by stable name whenever possible. A genuinely new tag must include
its domains, allowed scopes, and observable meaning, and a request.match.tags
entry must reference it as source=contract_local.

Request schema:
{schema}
"""


def render_extension_authoring_guide(*, rag_enabled: bool = True) -> str:
    """Tell Verifier how to answer exact requests using existing implementations."""

    if not isinstance(rag_enabled, bool):
        raise ValueError("rag_enabled must be a boolean")
    examples = EXAMPLES_PATH.read_text(encoding="utf-8").rstrip()
    retrieval_guidance = """Use any supplied ``retrieved_analogues`` as checker, sampler and strategy
references, not as replacement requirements. Frozen request semantics remain
authoritative. Exact deterministic component reuse remains mandatory."""
    component_reference_guidance = """Entries under ``related_component_references`` are read-only analogies: use their
structure when useful, but do not claim or call them unless the frozen target
actually satisfies their manifest requirements."""
    return f"""VERIFICATION FEATURE EXTENSION AUTHORING
=========================================
Use this only for Architect requests in architecture_contract.verification_extensions.
One request describes meaning; one Verifier feature_extensions bundle supplies the
contract-local implementation. Never edit verifier_tool or claim the bundle is a pool
entry. Reuse existing helpers and feature shapes before writing Python.

{retrieval_guidance}
Evidence passed to an extension assertion or coverage
classifier must be collected from the running DUT or driver monitor. A Python trace
reconstructed from expected inputs or scenario labels is expected evidence, not
observed evidence, even when it resembles a retrieved trace-based feature.

COMMON EXECUTABLE EVIDENCE BRIDGE
--------------------------------
For one rising-edge clock domain, prefer the protocol-independent public-port
recorder over inventing a protocol-event accessor or a nested mutable trace:

    from multigent.verifier_tool import (
        capture_public_port_trace, execute_checked_ready_valid_job,
    )

    # In an independently clocked/reset @contract_coverage test:
    evidence = await capture_public_port_trace(
        dut, <exact clock_name>, CONTRACT_SIGNAL_NAMES,
        extension_stimulus(dut, ...),
        timeout_cycles=<finite stimulus plus tail budget>, tail_cycles=3,
    )
    trace = evidence["cycle_trace"]
    # Each item is a flat {{exact_signal_name: raw_unsigned_integer}} sample
    # BEFORE the accepting rising edge. Read exact names from the contract.
    # No synthetic 'accepted', 'triggered' or 'cmd_hs' fields are supplied.
    assert extension_assertion(trace, ...) is True
    hits = extension_coverage(trace, ...)
    # No assertion that a runtime bin was hit: retain misses for stimulus feedback.
    _contract_record_extension_coverage(<exact request_id>, hits)

The recorder starts BEFORE the unstarted stimulus coroutine, finishes after the
specified tail, propagates failures, and times out instead of returning a partial
success. It needs no _contract_protocol_event_transaction binding. For multiple
independent clocks use the exact compiled multi-binding recorder instead.

Within extension_stimulus, a supported serialized ready/valid operation can be
activated without rebuilding its oracle/driver/ledger path:

    operation = next(op for op in CONTRACT_OPERATION_METADATA["operations"]
                     if op["operation_name"] == <exact operation_name>)
    await execute_checked_ready_valid_job(
        dut, <exact clock_name>, operation, <canonical input objects>,
        timeout_cycles=<finite bound>,
        first_input_lead_cycles=<0 or requested pre-command input lead>,
        output_stall_cycles=<0 or requested output stall>,
    )

This helper already checks accepted outputs against the golden, waits for REAL
completion, and records the complete job. Do not record that job a second time.
Declare reuse.helpers=["lifecycle.driver.checked_ready_valid_job"] for this
composite (plus any other helpers actually used). Its exact unshadowed import
delegates the required source/sink/accepted-command primitives; you need not
call those again solely to satisfy reuse. For the recorder, declare
"protocol.monitor.public_port_trace". Other helper IDs remain as resolved.
Collecting the last output is NOT completion: manually composed jobs must await
the contract-defined completion event before checked-job recording. For other
interfaces use their normative APIs; this helper is ready_valid-only. Neither
helper starts Clock or reset. The residual still owns its requested assertion,
legal bins, trigger checks, and parameter-shaped schedule. Do not fill unsupported
residual semantics with generic activity assertions.

Keep one compact reference ownership marker file when the base golden is
code-owned: reference_files must not be empty. A code-owned base needs only its
compact test carrier; do not duplicate its complete manual regression. Add only
the independently clocked/reset residual test and list both modules if separate.
All declared extension bins are required on pristine legal RTL. Do not declare
violation/timeout/early-drop bins that require a broken DUT to hit; those are
negative diagnostics, not required legal coverage. Never award legal coverage
for an unobserved trigger or empty trace.

Emit feature_extensions=[] when there are no requests. When requests exist, implement
only those missing features: supported sibling protocol, lifecycle, and operation
features remain tool-owned. Do not regenerate their drivers, assertions, coverage, or
golden logic. The bundle is the machine-readable manifest for the Verifier-owned code,
not a substitute for executable code.

Every bundle must keep request_id/domain/feature_name/target byte-for-byte equal to
the request and must define all three sibling branches: assertion, measured coverage,
and real stimulus. A verifier_python/protocol_driver branch names the exact generated
file and module-level symbol. Coverage predicates classify observed DUT evidence;
stimulus labels never create hits.

Every extension work item also supplies one
``required_coverage_obligation_id``. Put that exact ID in one test module's
``COVERAGE_OBLIGATIONS``. After calling the extension coverage classifier with
simulator-derived evidence, pass its returned bin-name collection to
``_contract_record_extension_coverage(<exact request_id>, hits)``. The trusted
runtime rejects undeclared bin names and adds every declared extension bin to the
same required coverage denominator as built-in protocol, lifecycle, and operation
bins. Pure predicate self-checks and solver witnesses do not record DUT coverage.
Missing runtime hits remain stimulus feedback, not correctness assertions.

Before writing source, construct this mechanical checklist from the exact request:
- ``bindings`` contains every ``required_observations[].name`` as an exact key;
- assertion, coverage, and stimulus name three distinct module-level functions;
- each branch declares only parameters its own function actually consumes (do not
  copy all request parameters into every branch);
- independent reference/configuration arguments (for example expected_payloads)
  belong in that branch's parameters, not in its observed-evidence arguments;
  their defaults are independent reference values, and calls may supply another
  independently selected value. Never relabel a required observation as configuration;
- each declared scenario is called with its exact parameter values;
- scenario parameters are actual keyword arguments of the named stimulus
  function, not a description of how its caller prepared the inputs. If the
  function accepts an explicit input sequence, bind that sequence; if it accepts
  a seed/count, implement those arguments and call it with those exact values;
- invoke each branch's named function. Similar classifiers are not interchangeable:
  record the bins returned by that branch's own coverage function under its exact
  request ID. Target every declared legal bin and retain any missing hits;
- when one job supplies evidence for multiple requests, reuse its actual stimulus
  implementation in their manifests. Do not declare uncalled wrapper symbols or
  rerun the job merely to satisfy metadata;
- one reachable cocotb test starts a free-running Clock for every independently
  driven clock signal used by that test (directly or through a reachable helper),
  starts any temporal observer before the stimulus, awaits the stimulus, asserts the
  assertion result, consumes and records the coverage result (even if empty).
  Importing Clock or only awaiting RisingEdge starts no clock.
Treat this checklist as a pre-return gate, not as optional guidance.
The observation names are semantic evidence requirements, not Architect-owned Python
types or trace schemas. Define the local record/list shape yourself from the frozen
signals, clocks, acceptance expressions, and required behavior. For example,
``transaction_trace`` can be a list of records captured only on real acceptance or
retirement edges, while ``cycle_trace`` can be a list of per-clock samples taken by a
concurrent DUT monitor. Bind those simulator-derived runtime objects under the exact
required observation names. Missing Python field names for such local records is a
Verifier implementation task and never an ARCHITECTURE_CONFLICT.
When ``protocol.monitor.contract_event_trace`` appears in
``required_reuse_component_ids``, do not hand-write that recorder. Import and call
its normative plural ``capture_protocol_event_traces`` entrypoint around the
extension stimulus. Even one binding is passed in a named mapping::

    profile, transaction = _contract_protocol_event_transaction(<exact names>)
    evidence_by_binding = await capture_protocol_event_traces(
        dut, {{"source": (profile, transaction)}},
        extension_stimulus(dut, ...),
        signal_names=CONTRACT_SIGNAL_NAMES,
    )
    evidence = evidence_by_binding["source"]
    assert extension_assertion(
        cycle_trace=evidence["cycle_trace"],
        transaction_trace=evidence["transaction_trace"], ...
    ) is True
    hits = extension_coverage(
        cycle_trace=evidence["cycle_trace"],
        transaction_trace=evidence["transaction_trace"], ...
    )
    _contract_record_extension_coverage(<exact request id>, hits)

If that component's ``runtime_bindings`` contains more than one exact binding,
the residual feature spans multiple channels or clock domains. Import
``capture_protocol_event_traces`` from the same module and capture them around
one shared stimulus instead of replaying the traffic once per binding::

    source_profile, source_transaction = _contract_protocol_event_transaction(
        <exact source profile>, <exact source transaction>
    )
    destination_profile, destination_transaction = _contract_protocol_event_transaction(
        <exact destination profile>, <exact destination transaction>
    )
    evidence_by_binding = await capture_protocol_event_traces(
        dut,
        {{
            "source": (source_profile, source_transaction),
            "destination": (destination_profile, destination_transaction),
        }},
        extension_stimulus(dut, ...),
        signal_names=CONTRACT_SIGNAL_NAMES,
    )

Both recorders start before that one stimulus and sample their own declared
clocks. Consume the appropriate ``evidence_by_binding`` entries in the residual
checker and classifier. Creating an unused destination trace, or executing the
same stimulus sequentially for source and destination traces, is invalid.

Do not confuse the two recorder ABIs. ``capture_public_port_trace`` returns flat
signal dictionaries. In contrast, each ``capture_protocol_event_traces`` binding
returns ``cycle_trace`` records with ``cycle``, ``signals``, and ``events``;
read a port as ``sample["signals"][<exact port>]``, never ``sample.get(<port>, 0)``.
Its ``transaction_trace`` contains accepted event records with ``cycle``,
``event``, and ``signals``. Never silently default a missing signal to zero: a
misspelled field must fail, not turn into apparently valid idle evidence.

For transport/forwarding contracts, preselect independent responder data and
error values before driving the destination, then compare accepted source
responses against those values AND the observed matching destination completion.
This is an independent transport oracle; no address-to-data function in the RTL
contract is needed. Deriving the expected value from the observed source response
would instead be circular. Scenario labels alone prove neither correspondence
nor wait/reset/error coverage.

Replace every placeholder with exact frozen values. The test still starts the
clock and any required sink/memory responder. Declare only the branch parameters
actually accepted and used by that branch. The collector proves provenance; it
does not implement the residual assertion, coverage predicate, or response model.
The underscored accessor and ``CONTRACT_SIGNAL_NAMES`` are pipeline-owned names
that will be appended to the module after your response. Call/read them as shown,
but never define, assign, copy, or emit their generated block or marker text.
For a protocol/lifecycle-only contract, use this minimal execution order rather
than inventing a separate trace format or delaying observation until after traffic::

    @cocotb.test(timeout_time=<finite>, timeout_unit="ns")
    @contract_coverage()
    async def extension_case(dut):
        clock_task = cocotb.start_soon(
            Clock(getattr(dut, <clock_name>), <period>, unit="ns").start()
        )
        try:
            profile, transaction = _contract_protocol_event_transaction(
                <profile_name>, <transaction_name>
            )
            evidence_by_binding = await capture_protocol_event_traces(
                dut, {{"source": (profile, transaction)}},
                extension_stimulus(dut, <only stimulus parameters>),
                signal_names=CONTRACT_SIGNAL_NAMES,
            )
            evidence = evidence_by_binding["source"]
            decision = extension_assertion(
                cycle_trace=evidence["cycle_trace"],
                transaction_trace=evidence["transaction_trace"],
                <only assertion parameters>,
            )
            # PROTOCOL ASSERTION [<request id>]
            assert decision is True, <useful failure context>
            hits = extension_coverage(
                cycle_trace=evidence["cycle_trace"],
                transaction_trace=evidence["transaction_trace"],
                <only coverage parameters>,
            )
            _contract_record_extension_coverage(<exact request id>, hits)
            # Missing runtime hits are not correctness-assertion failures.
            _contract_record_checked_stimulus(
                "directed",
                {{"scenario": <literal scenario>}},
                {{"extension_ok": True}},
                {{"extension_ok": bool(decision)}},
                operations=(), label=<same literal intent label>,
            )
        finally:
            clock_task.kill()

The placeholders above are explanatory and must all be replaced. The expected and
observed mappings deliberately have identical keys but independent origins. One
test may execute several declared scenarios, but do not declare speculative read,
write, reset, timing, or error scenarios that the residual requirement does not need.
Each ``STIMULUS_COVERAGE_INTENTS`` label must name an actually executed record and
may target several obligations only when that same traffic is intended to exercise
all of them; runtime bin hits, not the list, remain authoritative.
For an assertion wrapper, use an observable decision that the validator and test can
both enforce, for example ``ok, errors = check(trace); assert ok, '; '.join(errors);
return True``, followed by ``assert extension_assertion(observed_trace) is True`` in
the reachable cocotb test. Returning ``{{"passed": ok}}`` is not itself an assertion,
and pointing the bundle at a lower-level function whose return value the test ignores
is also invalid. Coverage records only bins justified by actual evidence, including
an empty hit set. Predicate feasibility is checked separately with contract-legal
positive and near-miss self-checks; these are not DUT coverage hits.

The named implementation file is not created from the bundle. It must also appear,
with exactly the same path, in this response's test_files or reference_model_files.
Only one-level ``tests/*.py`` and ``reference/*.py`` paths are accepted; never name a
``verification/*.py`` file. Define every named symbol at module scope in that file and
make it reachable from a generated ``tests/*.py`` cocotb entry point. Before returning,
cross-check the three bundle paths and symbols against the source files you emit.

Reachability alone is insufficient. Assertion and coverage calls must receive
simulator-derived observations, not literal values invented inside the test. If an
assertion function returns a Boolean, the generated test must actually assert that
return value; do not discard it. Consume the coverage sampler's returned evidence.
The stimulus function must drive a DUT signal or await a real reusable driver;
awaiting only Timer/RisingEdge and returning a marker is not stimulus. Literal values
are allowed only for keys declared in the branch parameters.

Every declared behavior-shaping parameter must be consumed by its executable branch;
copying it only into YAML or assigning it to ``_`` is not an implementation. Temporal
stimulus must use its cycle/window parameter to shape a real loop, clock wait, or
reusable driver call. Report unexecuted scenarios as stimulus gaps, not automatic
assertion/coverage-quality failures. Thus a tunable temporal stimulus may declare a schedule knob
(for example ``wait_cycles``), consume it in ``ClockCycles``/``range`` or a driver
call. Fixed contractual schedules need no invented configuration knob.
Changing an address alone does not exercise a timing scenario. Repair the bundle's
parameter/scenario metadata together with the executable calls when necessary.
Start a DUT-observing temporal coverage monitor concurrently
before the directed stimulus; observing only after the schedule completes misses the
event. If the target is a DUT-produced output channel, also start a code-owned campaign/driver
(or fully drive the non-target command/operand inputs) so the DUT can
produce VALID. An independent cocotb extension test must start every clock it uses
unless it invokes a code-owned campaign that starts those clocks. Require explicit observed-trigger
evidence (for example ``triggered`` or ``stall_count > 0``) before awarding a temporal
bin; an empty/idle trace must not satisfy a positive bin. Import every decorator root
before its decorated test is defined.
Temporal assertion/coverage requests must use a
simulator-derived multi-cycle trace/counter or a stateful monitor: reading VALID/READY,
BUSY, DONE, or ERROR once cannot prove a deadline, duration, duty cycle, or recovery
window. Coverage code must classify and return/record every exact bin name declared in
the bundle when their predicates match. Do not assert that observed DUT evidence
must reach a particular bin. Checking only the sampler's type/shape earns no credit. A generic
``sampled=True`` marker or raw instantaneous state is not bin coverage. These rules
apply equally to ``verifier_python`` and ``protocol_driver`` symbols.

For ``reuse.based_on_features``, copy every exact ID shown in the work item's
``reuse_first`` list. This list includes both Architect references and all
deterministically preserved tool-owned sibling features; do not shorten it to only the
closest related feature. The work item's ``component_resolution`` is a separate,
code-owned decision. Its ``call_contract`` is the normative, versioned
verifier_tool API for this run; it is implementation context, not a missing DUT or
Architect contract fact. Never return ARCHITECTURE_CONFLICT because a reusable API
is external to the hardware contract. Copy every ``required_reuse_component_ids``
value into ``reuse.helpers`` and call that entrypoint exactly as its call_contract
specifies from a reachable generated test/helper. Replace every template placeholder
with an exact frozen binding or real runtime value. Entries under
``pipeline_managed_reuse_component_ids`` are already installed and invoked by the
pipeline-generated block: do not list them in ``reuse.helpers``, instantiate them,
or duplicate their automatic behavior. Pure helpers marked ``dependency_callable``
may still be called as libraries from a local composition, without claiming
automatic assertion/coverage credit. Implement only ``residual_capabilities`` locally.
{component_reference_guidance}

An extension branch may call and compose the helpers listed by deterministic reuse,
but it may not claim that a helper alone is a new ``existing_primitive``. There is no
runtime registration implied by that feature-bundle claim. Register component
wiring explicitly with VERIFIER_COMPONENTS when needed. Put residual logic in a reachable
verifier_python wrapper (or a reachable protocol_driver stimulus wrapper) and call
the reusable helper from there. This prevents an inert manifest from masquerading as
an implemented extension.

Reusable built-in examples:
{examples}
"""


__all__ = [
    "BUNDLE_SCHEMA_PATH",
    "EXAMPLES_PATH",
    "FeatureExtensionError",
    "REQUEST_SCHEMA_PATH",
    "build_feature_extension_manifest",
    "decode_verifier_extension_transport",
    "extension_bundle_schema",
    "extension_request_schema",
    "extension_requests",
    "interface_vocabulary_extensions",
    "render_architect_extension_request_guide",
    "render_extension_authoring_guide",
    "render_requested_extension_worklist",
    "validate_architect_extension_requests",
    "validate_verifier_extension_bundles",
    "with_architect_extension_request_schema",
    "with_verifier_extension_bundle_schema",
]
