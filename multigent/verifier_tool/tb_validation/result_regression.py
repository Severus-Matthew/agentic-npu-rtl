"""Catch a demonstrated result check disappearing during a runtime repair."""

import ast
from collections import Counter
from collections.abc import Mapping
from pathlib import PurePath

from .errors import ArtifactValidationError


def _owned_sources(result):
    files = {}
    for section in ("reference_files", "test_files"):
        for item in result.get(section, []):
            try:
                files[item["path"]] = ast.parse(
                    item["content"].split("# === BEGIN CONTRACT-GENERATED", 1)[0]
                )
            except SyntaxError:
                return {}
    return files


def _failure_records(value):
    if isinstance(value, Mapping):
        if value.get("direct_annotated_assertion") and value.get("failure_role") == "assertion":
            yield value
        for key, nested in value.items():
            if key not in {"previous_verifier_output", "cycle_trace", "current_snapshot"}:
                yield from _failure_records(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _failure_records(nested)


def _call_root(expr, assignments):
    while isinstance(expr, (ast.Name, ast.Subscript)):
        if isinstance(expr, ast.Subscript):
            expr = expr.value
        else:
            if expr.id not in assignments:
                return None
            expr = assignments.pop(expr.id)
    return expr.func.id if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) else None


def _compared_field(node):
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        field = node.slice.value
        if isinstance(field, str):
            return field
    return None


def _calls(tree):
    return Counter(
        ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
    )


def _referenced_field(tree, field):
    for node in ast.walk(tree):
        if _compared_field(node) == field:
            return True
        if isinstance(node, ast.Attribute) and node.attr == field:
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"get", "getattr", "itemgetter"} and any(
                isinstance(arg, ast.Constant) and arg.value == field for arg in node.args
            ):
                return True
    return False


def validate_result_check_regression(baseline, candidate, runtime_evidence):
    """Flag only a narrow, reproducible loss of a previously executed comparison.

    A direct equality has to compare the same record field from two callable
    sources, and the old sources must still exist. If any replacement use of
    that field or new checks with opaque call paths are visible, other validation
    and simulation remain authoritative. This is not general Python equivalence.
    """
    if candidate.get("status") != "VERIFICATION_READY":
        return
    old, new = _owned_sources(baseline), _owned_sources(candidate)
    if not old or not new or old.keys() != new.keys():
        return
    for failure in _failure_records(runtime_evidence):
        try:
            filename = PurePath(failure["file"]).name
            line = int(failure["line"])
        except (KeyError, TypeError, ValueError):
            continue
        matches = [path for path in old if PurePath(path).name == filename]
        if len(matches) != 1:
            continue
        old_file, new_file = old[matches[0]], new[matches[0]]
        for fn in old_file.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            failed = next((stmt for stmt in fn.body if isinstance(stmt, ast.Assert) and stmt.lineno == line), None)
            if failed is None or not isinstance(failed.test, ast.Compare):
                continue
            test = failed.test
            if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
                continue
            left, right = test.left, test.comparators[0]
            field = _compared_field(left)
            if field is None or _compared_field(right) != field:
                continue
            assignments = {stmt.targets[0].id: stmt.value for stmt in fn.body
                           if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                           and isinstance(stmt.targets[0], ast.Name) and stmt.lineno < line}
            sources = {_call_root(left, assignments.copy()), _call_root(right, assignments.copy())}
            if None in sources or len(sources) != 2:
                continue
            replacement = next((node for node in new_file.body
                                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                                and node.name == fn.name), None)
            if replacement is None or any(_referenced_field(tree, field) for tree in new.values()):
                continue
            before_calls, after_calls = _calls(fn), _calls(replacement)
            harmless = {"enumerate", "len", "sum", "range", "int", "bool", "any", "all"}
            if set(after_calls - before_calls) - harmless - set(before_calls):
                continue
            # A moved oracle call or changed oracle body can be a valid refactor.
            left_behind = [source for source in sources if not any(_calls(t)[source] for t in new.values())]
            if not left_behind:
                continue
            if not any(
                isinstance(n, ast.FunctionDef) and n.name in left_behind
                and any(isinstance(m, ast.FunctionDef) and ast.dump(m) == ast.dump(n)
                        for m in new[path].body)
                for path, tree in old.items() for n in tree.body
            ):
                continue
            raise ArtifactValidationError(
                f"Runtime repair removed the executed result comparison for {field!r} "
                f"at {filename}:{line} and left its reference unused. Preserve an "
                "independent expected-versus-observed payload check. Correct stimulus, "
                "association or golden semantics against the contract. A trace with "
                "valid control and wrong result payload must still fail."
            )
