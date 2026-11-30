"""Separate observed checker violations from test execution/stimulus blockers.

These labels describe evidence, never whether the RTL or checker is at fault.
Coverage closure and whole-testbench qualification remain independent gates.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
import ast
import re


def source_assertion_feature(path: str | Path, line: int | None) -> str | None:
    """Identify a direct annotated assert, not an exception raised by its callee."""
    if not line:
        return None
    try:
        source=Path(path).read_text()
        lines=source.splitlines()
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node,ast.Assert) and node.lineno<=line<=getattr(node,'end_lineno',node.lineno)
                    and node.lineno>1):
                match=re.fullmatch(r'# (?:PROTOCOL|LLM-GENERATED OPERATION) ASSERTION \[([^\]]+)\]',
                                  lines[node.lineno-2].strip())
                if match:
                    return match.group(1)
    except (OSError,SyntaxError,ValueError):
        pass
    return None


def reusable_stimulus_frame(frames: Sequence[Mapping]) -> bool:
    """Recognize actual library-driver frames, never an exception/function name."""
    root = Path(__file__).resolve().parents[1]
    roots = (root / 'protocol/stimulus', root / 'operation/stimulus')
    protocol_components = root / 'protocol/components'
    driver_files = {
        root / relative for relative in (
            'protocol/components/axi4_lite/control_probes.py',
            'protocol/_shared/operation_memory_adapter.py',
            'protocol/_shared/bus_binding.py',
            'protocol/_shared/completion_scheduler.py',
        )
    }
    for frame in frames:
        candidate = Path(str(frame.get('file', '')))
        if not candidate.is_absolute() or not candidate.is_file():
            continue
        source = candidate.resolve()
        component_driver = source.name == 'driver.py' and source.parent.parent == protocol_components
        if component_driver or source in driver_files or any(source.is_relative_to(directory) for directory in roots):
            return True
    return False


def same_test_source(left: str, right: str) -> bool:
    """Match only the two supported spellings: test.py and tests/test.py."""
    def canonical(raw):
        path = PurePosixPath(raw)
        if path.is_absolute() or '..' in path.parts:
            return None
        if len(path.parts) == 1:
            path = PurePosixPath('tests') / path
        return path.as_posix() if path.parts and path.parts[0] == 'tests' else None
    a, b = canonical(left), canonical(right)
    return a is not None and a == b


def execution_role_bindings(bundles: Sequence, source_path: str) -> dict[str, str]:
    """Use exact declared implementation symbols, not function-name heuristics."""
    roles: dict[str, set[str]] = {}
    for bundle in bundles:
        if not isinstance(bundle, Mapping):
            continue
        for role in ("assertion", "coverage", "stimulus"):
            branch = bundle.get(role, {})
            implementation = branch.get("implementation", {}) if isinstance(branch, Mapping) else {}
            if (isinstance(implementation, Mapping)
                    and implementation.get("kind") in {"verifier_python", "protocol_driver"}
                    and isinstance(implementation.get("file"), str)
                    and same_test_source(implementation["file"], source_path)
                    and isinstance(implementation.get("symbol"), str)):
                roles.setdefault(implementation["symbol"], set()).add(role)
    return {symbol: next(iter(values)) for symbol, values in roles.items() if len(values) == 1}


def exception_role(frames: Sequence[Mapping], bindings: Mapping[str, str],
                   feature: str | None) -> str:
    """The innermost declared role owns helper exceptions, including timeouts."""
    if feature == "verifier.configuration_precondition":
        return "configuration"
    for frame in reversed(frames):
        role = bindings.get(frame.get("function"))
        if role in {"assertion", "coverage", "stimulus"}:
            return role
    return "assertion" if feature else "unknown"


def assess_execution(records: Sequence[Mapping], *, assertion_failures: Sequence = (),
                     tests: int | None = None, failures: int | None = None) -> dict:
    """No failure-by-complement and no PASS from an unexecuted assertion.

    Legacy records without role provenance stay unclassified. The simulator's
    overall failures are retained separately; they are not a checker denominator.
    """
    def tests_for(predicate):
        return sorted({str(record.get("test", "unknown_test")) for record in records if predicate(record)})

    checker = tests_for(lambda r: r.get("failure_role") == "assertion"
                        and r.get("failure_kind") == "CHECKER_VIOLATION")
    stimulus = tests_for(lambda r: r.get("failure_role") == "stimulus")
    errors = tests_for(lambda r: r.get("failure_role") in {"assertion", "coverage", "configuration"}
                       and r.get("failure_kind") != "CHECKER_VIOLATION")
    unknown = tests_for(lambda r: r.get("failure_role", "unknown") == "unknown")
    # A code-owned legacy assertion may have no structured record. Keep it
    # visible, but do not reinterpret arbitrary legacy AssertionErrors as FAIL.
    status = "FAIL" if checker else "NOT_EVALUATED"
    if not checker and not records and not assertion_failures and tests and failures == 0:
        status = "NO_FAILURE_OBSERVED"
    return {
        "checker_status": status,
        "checker_failed_tests": checker,
        "stimulus_blocked_tests": stimulus,
        "execution_error_tests": errors,
        "unclassified_tests": unknown,
        "stimulus_failures_excluded_from_checker_fail": True,
        "unexecuted_checks_are_not_pass": True,
        "simulator_tests": tests,
        "simulator_failures": failures,
    }
