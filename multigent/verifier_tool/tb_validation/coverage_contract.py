"""Validate generated monitor, sampling and contract-accessor wiring."""

from __future__ import annotations

import ast
import math
from typing import Any, Mapping

from .errors import ArtifactValidationError
from .validator import extract_literal_coverage_obligations

def extract_coverage_obligations(filename: str, content: str) -> set[str]:
    """Read a literal module-level traceability declaration from generated tests."""
    try:
        return extract_literal_coverage_obligations(filename, content)
    except (SyntaxError, ValueError) as exc:
        raise ArtifactValidationError(str(exc)) from exc



def validate_runtime_coverage_instrumentation(
    test_contents: list[str], context: Mapping[str, Any], *,
    automatic_carrier_indices: set[int] | None = None,
) -> None:
    """Require every cocotb test to run the generated TB snapshot monitor."""

    clock_name = str(
        context["frozen_architecture"]["interface_contract"].get("clock", "")
    )
    for index, content in enumerate(test_contents):
        tree = ast.parse(content, mode="exec")
        cocotb_aliases = {"cocotb", "_contract_cocotb"} | {
            alias.asname or "cocotb"
            for node in tree.body if isinstance(node, ast.Import)
            for alias in node.names if alias.name == "cocotb"
        }
        direct_test_aliases = {
            alias.asname or alias.name
            for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == "cocotb"
            for alias in node.names if alias.name == "test"
        }
        if any(
            (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == "contract_coverage")
            or (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == "contract_coverage")
            or (isinstance(node, ast.ImportFrom) and any(
                (alias.asname or alias.name) == "contract_coverage"
                and (node.module != "multigent.verifier_tool" or alias.name != "contract_coverage")
                for alias in node.names))
            for node in ast.walk(tree)
        ):
            raise ArtifactValidationError("Generated tests must not shadow the trusted contract_coverage decorator")
        imported = any(
            isinstance(node, ast.ImportFrom)
            and node.module == "multigent.verifier_tool"
            and any(
                alias.name == "contract_coverage" and alias.asname in (None, "contract_coverage")
                for alias in node.names
            )
            for node in tree.body
        )
        cocotb_tests = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            cocotb_decorators = [
                decorator
                for decorator in node.decorator_list
                if (
                isinstance(decorator, ast.Call)
                and (
                    (isinstance(decorator.func, ast.Attribute)
                     and isinstance(decorator.func.value, ast.Name)
                     and decorator.func.value.id in cocotb_aliases
                     and decorator.func.attr == "test")
                    or (isinstance(decorator.func, ast.Name) and decorator.func.id in direct_test_aliases)
                )
                )
            ]
            if not cocotb_decorators:
                continue
            cocotb_tests.append(node.name)
            keywords = {
                keyword.arg
                for keyword in cocotb_decorators[0].keywords
                if keyword.arg is not None
            }
            if not {"timeout_time", "timeout_unit"} <= keywords:
                raise ArtifactValidationError(
                    f"Cocotb test {node.name} must declare timeout_time and "
                    "timeout_unit in @cocotb.test()"
                )
            timeout_values = {keyword.arg: keyword.value for keyword in cocotb_decorators[0].keywords}
            try:
                duration = ast.literal_eval(timeout_values["timeout_time"])
                unit = ast.literal_eval(timeout_values["timeout_unit"])
            except (ValueError, TypeError, SyntaxError):
                duration, unit = None, None
            if (isinstance(duration, bool) or not isinstance(duration, (int, float))
                or (isinstance(duration, float) and not math.isfinite(duration)) or duration <= 0
                or not isinstance(unit, str) or unit not in {"step", "fs", "ps", "ns", "us", "ms", "sec"}):
                raise ArtifactValidationError(
                    f"Cocotb test {node.name} requires a positive finite literal timeout and supported timeout_unit"
                )
            coverage_decorators = [
                decorator
                for decorator in node.decorator_list
                if (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Name)
                and decorator.func.id == "contract_coverage"
                )
            ]
            if not coverage_decorators:
                raise ArtifactValidationError(
                    f"Cocotb test {node.name} must use @contract_coverage()"
                )
            if len(coverage_decorators) != 1 or any(
                decorator.args or decorator.keywords
                for decorator in coverage_decorators
            ):
                raise ArtifactValidationError(
                    f"Cocotb test {node.name} must call @contract_coverage() "
                    "with no positional or keyword arguments; coverage obligations "
                    "are installed by the deterministic tool"
                )
            if node.decorator_list.index(coverage_decorators[0]) < node.decorator_list.index(cocotb_decorators[0]):
                raise ArtifactValidationError(
                    f"Cocotb test {node.name} must place @contract_coverage() below @cocotb.test()"
                )
        if not cocotb_tests and index not in (automatic_carrier_indices or set()):
            raise ArtifactValidationError(
                "Every generated test file must contain at least one @cocotb.test()"
            )
        if cocotb_tests and not imported:
            raise ArtifactValidationError(
                "Generated cocotb tests must import contract_coverage from "
                "multigent.verifier_tool"
            )
        manual_monitor_calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (
                (
                    isinstance(node.func, ast.Name)
                    and node.func.id == "_contract_generated_monitor"
                )
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "_contract_generated_monitor"
                )
            )
        ]
        if manual_monitor_calls:
            raise ArtifactValidationError(
                "Generated cocotb tests must not start _contract_generated_monitor "
                "manually; @contract_coverage() owns exactly one monitor and resets "
                "the per-test protocol/lifecycle/coverage state"
            )
        direct_clock_drives = {
            target.value.attr
            for assignment in ast.walk(tree)
            if isinstance(assignment, (ast.Assign, ast.AnnAssign))
            for target in (
                assignment.targets
                if isinstance(assignment, ast.Assign)
                else [assignment.target]
            )
            if isinstance(target, ast.Attribute)
            and target.attr == "value"
            and isinstance(target.value, ast.Attribute)
            and isinstance(target.value.value, ast.Name)
            and target.value.value.id == "dut"
            and target.value.attr == clock_name
        }
        if direct_clock_drives:
            raise ArtifactValidationError(
                f"Generated cocotb tests must run {clock_name} with a free-running "
                "cocotb Clock; direct test writes to the monitored clock can deadlock"
            )



def validate_generated_accessor_bindings(
    test_contents: list[str], context: Mapping[str, Any]
) -> None:
    """Reject literal accessor IDs absent from the actual frozen bindings."""
    from multigent.verifier_tool.protocol.stimulus import build_protocol_stimulus_plan

    plan = build_protocol_stimulus_plan(context["frozen_architecture"]["interface_contract"])
    channel_pairs = {(str(group["name"]), str(name))
                     for group in plan.get("groups", []) for name in group.get("channels", {})}
    profiles = plan.get("feature_plan", {}).get("bindings", {}).get("protocol_semantics", {}).get("profiles", [])
    event_pairs = {(str(profile["name"]), str(transaction["name"]))
                   for profile in profiles for transaction in profile.get("transactions", [])}
    accessors = {
        "_contract_protocol_channel": (("protocol_group", "protocol_channel"), channel_pairs),
        "_contract_protocol_event_transaction": (("profile_name", "transaction_name"), event_pairs),
    }
    for content in test_contents:
        for call in ast.walk(ast.parse(content)):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id not in accessors:
                continue
            names, valid = accessors[call.func.id]
            values = {name: node for name, node in zip(names, call.args)}
            values.update({keyword.arg: keyword.value for keyword in call.keywords})
            if not all(isinstance(values.get(name), ast.Constant) and isinstance(values[name].value, str) for name in names):
                continue  # Dynamic bindings must qualify through simulation.
            pair = tuple(values[name].value for name in names)
            if pair not in valid:
                raise ArtifactValidationError(
                    f"Generated test calls {call.func.id} with unknown frozen binding {pair!r}; "
                    "use the exact generated accessor in resolved component runtime_bindings"
                )



def validate_operation_coverage_sampling(
    test_contents: list[str], operation_coverage: list[Mapping[str, Any]],
) -> None:
    """Require exact checked-job ledger hooks, not test-authored coverage values."""

    required_operations = {str(item.get("operation_name")) for item in operation_coverage}
    if not required_operations:
        return
    recorder_calls = 0
    raw_recorder_calls = 0
    checked_operations: set[str] = set()
    sampled: set[str] = set()
    unlinked_samples = 0
    for content in test_contents:
        tree = ast.parse(content, mode="exec")
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "record_stimulus"
            ):
                raw_recorder_calls += 1
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_contract_record_checked_stimulus"
            ):
                recorder_calls += 1
                operation_nodes = [
                    keyword.value
                    for keyword in node.keywords
                    if keyword.arg == "operations"
                ]
                try:
                    operations = ast.literal_eval(operation_nodes[0])
                except (IndexError, TypeError, ValueError, SyntaxError) as exc:
                    raise ArtifactValidationError(
                        "Every _contract_record_checked_stimulus call needs one "
                        "literal operations tuple"
                    ) from exc
                if (
                    not isinstance(operations, (list, tuple))
                    or not all(isinstance(item, str) for item in operations)
                ):
                    raise ArtifactValidationError(
                        "_contract_record_checked_stimulus operations must be a "
                        "literal string tuple (empty for protocol/reset-only records)"
                    )
                checked_operations.update(operations)
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "sample_operation"
                and len(node.args) >= 3
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                continue
            has_stimulus_id = len(node.args) >= 4 or any(
                keyword.arg == "stimulus_id" for keyword in node.keywords
            )
            if not has_stimulus_id:
                unlinked_samples += 1
            operation_name = node.args[0].value
            sampled.add(operation_name)
    if raw_recorder_calls:
        raise ArtifactValidationError(
            "Generated operation tests must use the code-inserted "
            "_contract_record_checked_stimulus helper, not raw record_stimulus"
        )
    if recorder_calls == 0:
        raise ArtifactValidationError(
            "Generated operation tests must call "
            "_contract_record_checked_stimulus so catalog operation assertions "
            "run before stimulus evidence is persisted"
        )
    if unlinked_samples:
        raise ArtifactValidationError(
            "Every sample_operation call must reference the stimulus_id returned "
            "by _contract_record_checked_stimulus as its fourth argument"
        )
    missing_checks = sorted(required_operations - checked_operations)
    unknown_checks = sorted(checked_operations - required_operations)
    if missing_checks or unknown_checks:
        raise ArtifactValidationError(
            "Catalog operation checks must name the exact contract operations; "
            f"missing={missing_checks}, unknown={unknown_checks}"
        )
