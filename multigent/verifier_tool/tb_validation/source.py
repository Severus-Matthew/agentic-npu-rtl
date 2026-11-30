"""Validate and normalize owned Python source without importing an agent."""

from __future__ import annotations

import ast
import copy
from pathlib import Path
from typing import Any, Mapping

from multigent.verifier_tool.pool.role_pool import signals_with_coverage_tags

from .errors import ArtifactValidationError

_FORBIDDEN_IMPORT_ROOTS = {
    "os", "sys", "io", "builtins", "ctypes", "pickle", "shutil", "subprocess", "socket", "requests", "urllib", "http", "pathlib", "glob", "importlib"
}
_FORBIDDEN_CALL_NAMES = {"open", "exec", "eval", "compile", "__import__"}
_FORBIDDEN_CALL_ATTRIBUTES = {
    "system", "popen", "run", "call", "check_call", "check_output",
    "read_text", "read_bytes", "write_text", "write_bytes", "open", "glob", "rglob"
}


def _owned_python_modules(result):
    modules, bare = {}, {}
    for field, owner in (("reference_files", "reference"), ("test_files", "tests")):
        for item in result.get(field, []):
            path = Path(str(item.get("path", "")))
            if path.suffix != '.py' or len(path.parts) > 2 or '..' in path.parts:
                continue
            name = path.stem
            modules[f'{owner}.{name}'] = item['content']
            bare.setdefault(name, []).append(item['content'])
    modules.update({name: values[0] for name, values in bare.items() if len(values) == 1})
    return modules


def _owned_checker_proof_tree(tree, owned_sources, method_name):
    """Expose only statically unmodified owned class imports to existing proof.

    This is an AST-only view. Never execute/import candidate helpers, and never
    exempt unknown receivers or omit capability validation of the original files.
    """
    from multigent.verifier_tool.orchestration.source_origin import ImportedAPIs

    body, found = [], False
    for statement in tree.body:
        if not isinstance(statement, ast.ImportFrom) or statement.level or statement.module not in owned_sources:
            body.append(statement)
            continue
        try:
            source = ast.parse(owned_sources[statement.module])
        except SyntaxError:
            body.append(statement)
            continue
        remaining = []
        for alias in statement.names:
            classes = [node for node in source.body if isinstance(node, ast.ClassDef) and node.name == alias.name]
            unsafe = any(
                (isinstance(node, ast.Name) and node.id == alias.name and isinstance(node.ctx, (ast.Store, ast.Del)))
                or (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == alias.name)
                or (isinstance(node, ast.alias) and (node.name == '*' or (node.asname or node.name.split('.')[0]) == alias.name))
                or (isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del))
                    and (node.attr == method_name or node.attr.startswith('__')))
                or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in {'setattr', 'delattr', 'globals', 'locals', 'vars'})
                for node in ast.walk(source))
            if len(classes) != 1 or unsafe:
                remaining.append(alias)
                continue
            definition = copy.deepcopy(classes[0])
            if method_name == "read_bytes" and _uses_plain_dataclass(classes[0], ImportedAPIs(source)):
                # The standard bare decorator preserves explicitly defined methods.
                # Only the AST proof view removes it.
                definition.decorator_list.clear()
            definition.name = alias.asname or alias.name
            body.append(definition)
            found = True
        if remaining:
            replacement = copy.copy(statement)
            replacement.names = remaining
            body.append(replacement)
    return ast.Module(body=body, type_ignores=[]) if found else tree


def _uses_plain_dataclass(node, origins):
    decorators = node.decorator_list
    return len(decorators) == 1 and origins.resolve(decorators[0], decorators[0]) == "dataclasses.dataclass"


def _retains_owned_memory_receiver(load, parents, constructors):
    """Prove a local responder only stores the object for direct method calls."""
    call = parents.get(load)
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        return False
    owner = constructors.get(call.func.id)
    if owner is None:
        return False
    initializer = next((item for item in owner.body
                        if isinstance(item, ast.FunctionDef) and item.name == "__init__"), None)
    if initializer is None or initializer.decorator_list or load not in call.args:
        return False
    args = initializer.args.posonlyargs + initializer.args.args
    index = call.args.index(load) + 1
    if index >= len(args) or any(isinstance(arg, ast.Starred) for arg in call.args):
        return False
    receiver, argument = args[0].arg, args[index].arg
    uses = [node for node in ast.walk(initializer) if isinstance(node, ast.Name) and node.id == argument]
    if len(uses) != 1:
        return False
    assignment = parents.get(uses[0])
    if (not isinstance(assignment, ast.Assign) or assignment.value is not uses[0]
            or assignment not in initializer.body or len(assignment.targets) != 1):
        return False
    field = assignment.targets[0]
    if (not isinstance(field, ast.Attribute) or not isinstance(field.value, ast.Name)
            or field.value.id != receiver or field.attr.startswith("__")):
        return False
    if any(
        (isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
         and member.name == field.attr)
        or (not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and any(isinstance(node, ast.Name) and node.id == field.attr
                    and isinstance(node.ctx, (ast.Store, ast.Del))
                    for node in ast.walk(member)))
        for member in owner.body
    ):
        return False
    for attribute in ast.walk(owner):
        if not isinstance(attribute, ast.Attribute) or attribute.attr != field.attr or attribute is field:
            continue
        method = parents.get(attribute)
        invocation = parents.get(method)
        if (not isinstance(attribute.ctx, ast.Load) or not isinstance(method, ast.Attribute)
                or method.value is not attribute or method.attr.startswith("__")
                or not isinstance(invocation, ast.Call) or invocation.func is not method):
            return False
    return True


def _local_checker_run_calls(tree: ast.AST, owned_sources=None, *, method_name="run") -> set[ast.Call]:
    """Recognize direct calls to a locally defined, unmodified helper method.

    ``self.run()`` is a common cocotb observer entry point, not subprocess.run.
    The same proof distinguishes a local memory read from Path.read_bytes().
    Unknown or escaping receivers remain forbidden, and capability checks
    still apply to each owned method body.
    """
    if owned_sources:
        return _local_checker_run_calls(
            _owned_checker_proof_tree(tree, owned_sources, method_name),
            method_name=method_name,
        )
    from multigent.verifier_tool.orchestration.source_origin import ImportedAPIs, statement_suite

    origins = ImportedAPIs(tree)
    parents = origins.parents
    targets = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.Delete)):
            targets.extend(node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets.append(node.target)
    if any(isinstance(target, ast.Attribute) and target.attr == method_name for target in targets):
        return set()  # Do not exempt a rebound method.
    permitted = set()
    safe_classes = set()
    local_constructors = {}
    for cls in ast.walk(tree):
        if not isinstance(cls, ast.ClassDef) or cls.bases or cls.keywords:
            continue
        if cls.decorator_list and not (method_name == "read_bytes" and _uses_plain_dataclass(cls, origins)):
            continue
        methods = {node.name: node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        if (method_name == "read_bytes" and parents.get(cls) is tree and not cls.decorator_list
                and not {"__new__", "__getattribute__", "__getattr__", "__setattr__", "__delattr__"} & methods.keys()
                and sum(isinstance(n, ast.FunctionDef) and n.name == "__init__" for n in cls.body) == 1):
            local_constructors[cls.name] = cls
        implementation = methods.get(method_name)
        if implementation is None or implementation.decorator_list or {'__getattr__', '__getattribute__', '__new__'} & methods.keys():
            continue
        if method_name == "read_bytes" and {"__setattr__", "__delattr__"} & methods.keys():
            continue
        if any(isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign))
               and any(isinstance(target, ast.Name) and target.id == method_name
                       for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))
               for node in cls.body):
            continue
        if any(isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)) and node.attr.startswith('__')
               for node in ast.walk(cls)):
            continue
        if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'setattr'
               for node in ast.walk(cls)):
            continue
        if parents.get(cls) is tree:
            safe_classes.add(cls.name)
        for method in methods.values():
            arguments = method.args.posonlyargs + method.args.args
            if not arguments or method.decorator_list:
                continue
            receiver = arguments[0].arg
            if any(isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == receiver
                   for node in ast.walk(method)):
                continue
            for node in ast.walk(method):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == method_name and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == receiver):
                    continue
                owner = parents.get(node)
                while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    owner = parents.get(owner)
                if owner is method:
                    permitted.add(node)
    # Also accept ``agent = LocalObserver(...); agent.run()``. This is not a
    # blanket exemption for a method name: require an unshadowed plain class,
    # one direct local constructor assignment, no receiver reassignment/escape,
    # and no dynamic attribute mutation. All method bodies still undergo the
    # same forbidden import/call checks in _validate_python_content.
    rebound = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del))}
    rebound.update(node.arg for node in ast.walk(tree) if isinstance(node, ast.arg))
    rebound.update(node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))
    rebound.update(target.value.id for target in targets if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name))
    rebound.update(alias.asname or alias.name.split('.')[0] for node in ast.walk(tree)
                   if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names)
    duplicate_classes = {name for name in safe_classes | local_constructors.keys()
                         if sum(isinstance(n, ast.ClassDef) and n.name == name for n in ast.walk(tree)) != 1}
    safe_classes -= rebound | duplicate_classes
    if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {'setattr','delattr'} for node in ast.walk(tree)):
        return permitted
    def dynamic_access(node):
        if isinstance(node, ast.Attribute):
            return node.attr in {"__dict__", "__class__", "__setattr__", "__getattribute__"}
        if not isinstance(node, ast.Name):
            return False
        if node.id != "getattr":
            return node.id in {"globals", "locals", "vars"}
        call = parents.get(node)
        return not (
            isinstance(call, ast.Call) and call.func is node and len(call.args) == 2
            and isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str)
            and not call.args[1].value.startswith("_")
            and call.args[1].value != method_name
            and origins.resolve(node, node) == "builtins.getattr"
        )

    constructor_proof_is_static = bool(local_constructors) and not any(dynamic_access(node) for node in ast.walk(tree))
    owned_retention = {
        name: cls for name, cls in local_constructors.items()
        if constructor_proof_is_static and name not in rebound | duplicate_classes
    }
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        arguments = {arg.arg for arg in [*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs]}
        for assignment in ast.walk(function):
            if not (isinstance(assignment, ast.Assign) and len(assignment.targets) == 1
                    and isinstance(assignment.targets[0], ast.Name)
                    and isinstance(assignment.value, ast.Call) and isinstance(assignment.value.func, ast.Name)
                    and assignment.value.func.id in safe_classes):
                continue
            owner = parents.get(assignment)
            while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                owner = parents.get(owner)
            if owner is not function:
                continue
            suite = statement_suite(assignment, parents)
            following = suite[suite.index(assignment) + 1:] if suite else ()
            receiver = assignment.targets[0].id
            if receiver in arguments or not following:
                continue
            stores = [n for n in ast.walk(function) if isinstance(n, ast.Name) and n.id == receiver and isinstance(n.ctx, (ast.Store, ast.Del))]
            if len(stores) != 1:
                continue
            loads = [n for n in ast.walk(function) if isinstance(n, ast.Name) and n.id == receiver and isinstance(n.ctx, ast.Load)]
            escaping = [n for n in loads if (
                not (isinstance(parents.get(n), ast.Attribute) and not parents[n].attr.startswith("__"))
                and not _retains_owned_memory_receiver(n, parents, owned_retention)
            )]
            if escaping:
                # A straight-line call immediately after construction resolves the
                # method before a later statement can pass the receiver elsewhere.
                immediate = following[0]
                if (method_name != "run"
                        or not isinstance(immediate, (ast.Assign, ast.AnnAssign, ast.Expr, ast.Return))
                        or min(n.lineno for n in escaping) <= immediate.end_lineno):
                    continue
                following = [immediate]
            dominated_scope = set(following)
            for node in ast.walk(function):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == method_name and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == receiver and node.lineno > assignment.lineno):
                    owner = parents.get(node)
                    dominated = False
                    while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        dominated |= owner in dominated_scope
                        owner = parents.get(owner)
                    if owner is function and dominated:
                        permitted.add(node)
    return permitted


def normalize_owned_source_collections(
    result: Mapping[str, Any],
) -> dict[str, Any]:
    """Route explicitly rooted Python files to their declared owner.

    Structured model output occasionally puts ``tests/foo.py`` in
    ``reference_files`` (or the inverse) even though the path itself is
    unambiguous.  Treating that clerical envelope error as source-semantic
    failure wastes every repair attempt because the source body is already
    assigned to the correct root.  Bare filenames remain in their original
    collection and all later safety/collision validation still applies.
    """

    normalized = copy.deepcopy(dict(result))
    if normalized.get("status") != "VERIFICATION_READY":
        return normalized
    routed: dict[str, list[dict[str, Any]]] = {
        "reference_files": [],
        "test_files": [],
    }
    for field in ("reference_files", "test_files"):
        for raw_item in normalized.get(field, []):
            item = copy.deepcopy(dict(raw_item))
            parts = Path(str(item.get("path", ""))).parts
            destination = field
            if len(parts) == 2 and parts[0] == "reference":
                destination = "reference_files"
            elif len(parts) == 2 and parts[0] == "tests":
                destination = "test_files"
            routed[destination].append(item)
    normalized.update(routed)
    return normalized



def safe_python_filename(raw: str, *, owned_root: str | None = None) -> str:
    path = Path(str(raw))
    if path.is_absolute() or ".." in path.parts:
        raise ArtifactValidationError(f"Unsafe verification Python path: {raw!r}")
    parts = path.parts
    if len(parts) == 1:
        filename = parts[0]
    elif len(parts) == 2 and owned_root is not None and parts[0] == owned_root:
        filename = parts[1]
    else:
        expected = f"{owned_root}/<file>.py" if owned_root else "<file>.py"
        raise ArtifactValidationError(f"Verification Python path {raw!r} is outside its owned root; expected {expected}")
    normalized = Path(filename)
    if normalized.suffix != ".py" or normalized.name.startswith("."):
        raise ArtifactValidationError(f"Invalid verification Python filename: {raw!r}")
    return normalized.name



def canonical_test_module(raw: str) -> str:
    """Normalize verifier plan references to a cocotb Python module stem.

    Accepted forms include ``test_core``, ``test_core.py``,
    ``tests/test_core.py``, ``tests.test_core``, and pytest-style selectors such
    as ``tests/test_core.py::test_backpressure``. Cocotb's runner consumes test
    *modules*, so any ``::...`` selector is intentionally reduced to its owning
    module. The generated test file remains the authority for which cocotb tests
    exist inside that module.
    """

    value = str(raw).strip()
    if not value:
        raise ArtifactValidationError("Empty verification test module reference")

    if "::" in value:
        module_part, selector = value.split("::", 1)
        if not module_part.strip() or not selector.strip():
            raise ArtifactValidationError(
                f"Malformed verification test selector: {raw!r}"
            )
        value = module_part.strip()

    if value.startswith("tests."):
        value = value[len("tests."):]

    if "/" in value or "\\" in value:
        value = value.replace("\\", "/")
        filename = safe_python_filename(value, owned_root="tests")
        value = Path(filename).stem
    elif value.endswith(".py"):
        if Path(value).name != value:
            raise ArtifactValidationError(f"Unsafe verification test module reference: {raw!r}")
        value = Path(value).stem

    if not value.isidentifier():
        raise ArtifactValidationError(
            f"Verification test module reference {raw!r} is not a flat importable Python module"
        )
    return value



def normalize_plan_test_modules(plan: Mapping[str, Any]) -> None:
    """Canonicalize test-module references before semantic validation/write.

    ``test_modules`` itself must contain unique modules. Regression groups may
    enumerate individual pytest-style selectors from the same generated file;
    those collapse to a single owning cocotb module while preserving first-seen
    order. Every group is constrained to declared ``test_modules``.
    """

    if not isinstance(plan, dict):
        raise ArtifactValidationError("verification_plan must be a mutable mapping")

    modules = [canonical_test_module(item) for item in plan["test_modules"]]
    if len(modules) != len(set(modules)):
        raise ArtifactValidationError("verification_plan.test_modules contains duplicate module references")
    plan["test_modules"] = modules
    declared = set(modules)

    groups = plan.get("regression_groups")
    if not isinstance(groups, dict):
        raise ArtifactValidationError("verification_plan.regression_groups must be a mapping")
    for group_name in ("smoke", "targeted", "full"):
        normalized: list[str] = []
        seen: set[str] = set()
        for item in groups[group_name]:
            module = canonical_test_module(item)
            if module not in seen:
                normalized.append(module)
                seen.add(module)
        unknown = sorted(seen - declared)
        if unknown:
            raise ArtifactValidationError(
                f"verification_plan.regression_groups.{group_name} references undeclared test modules: {unknown}"
            )
        groups[group_name] = normalized



def validate_tool_imports(result: Mapping[str, Any]) -> None:
    from multigent.verifier_tool.orchestration.python_preflight import invalid_tool_imports
    errors = []
    for field in ("reference_files", "test_files"):
        for item in result.get(field, []):
            try:
                tree = ast.parse(item["content"])
            except SyntaxError:
                continue  # Canonical Python validation owns syntax diagnostics.
            errors.extend(invalid_tool_imports(tree, item["path"]))
    if errors:
        raise ArtifactValidationError("; ".join(errors))



def validate_python_content(
    filename: str, content: str, *, cocotb_required: bool,
    cocotb_forbidden: bool = False,
    owned_sources: Mapping[str, str] | None = None,
) -> None:
    if not content.strip():
        raise ArtifactValidationError(f"Generated Python file {filename} is empty")
    normalized_content = content.lower()
    placeholder_markers = (
        "full source omitted",
        "source omitted",
        "implementation omitted",
        "executable omitted",
        "omitted here",
        "placeholder removed",
        "actual artifact generation",
    )
    if any(marker in normalized_content for marker in placeholder_markers):
        raise ArtifactValidationError(
            f"Generated Python file {filename} contains omitted/placeholder source"
        )
    try:
        tree = ast.parse(content, filename=filename, mode="exec")
    except SyntaxError as exc:
        if any(line.strip().startswith("```") for line in content.splitlines()):
            raise ArtifactValidationError(f"Generated Python file {filename} contains Markdown fences outside valid Python") from exc
        raise ArtifactValidationError(f"Generated Python file {filename} has syntax error: {exc.msg}") from exc

    from multigent.verifier_tool.orchestration.python_preflight import invalid_tool_imports
    import_errors = invalid_tool_imports(tree, filename)
    if import_errors:
        raise ArtifactValidationError("; ".join(import_errors))

    if cocotb_required and any(isinstance(node, ast.Raise) for node in tree.body):
        raise ArtifactValidationError(
            f"Generated test file {filename} contains a top-level raise instead of executable tests"
        )

    imported_cocotb = False
    cocotb_module_aliases: set[str] = set()
    cocotb_test_aliases: set[str] = set()
    local_checker_calls = _local_checker_run_calls(tree, owned_sources)
    if any(isinstance(node, ast.Attribute) and node.attr == "read_bytes" for node in ast.walk(tree)):
        local_checker_calls.update(_local_checker_run_calls(tree, owned_sources, method_name="read_bytes"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                imported_cocotb = imported_cocotb or root == "cocotb"
                if root == "cocotb":
                    cocotb_module_aliases.add(alias.asname or root)
                if root in _FORBIDDEN_IMPORT_ROOTS:
                    raise ArtifactValidationError(f"Generated verification file {filename} imports forbidden capability {root}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".", 1)[0]
            imported_cocotb = imported_cocotb or root == "cocotb"
            if module == "cocotb":
                cocotb_test_aliases.update(
                    alias.asname or alias.name for alias in node.names if alias.name == "test"
                )
            if root in _FORBIDDEN_IMPORT_ROOTS:
                raise ArtifactValidationError(f"Generated verification file {filename} imports forbidden capability {root}")
            if module == "cocotb.result" and any(alias.name == "SimTimeoutError" for alias in node.names):
                raise ArtifactValidationError(
                    f"Generated test file {filename} uses obsolete cocotb 2.x API: import SimTimeoutError from cocotb.triggers, not cocotb.result"
                )
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALL_NAMES:
                raise ArtifactValidationError(f"Generated verification file {filename} calls forbidden capability {node.func.id}")
            if isinstance(node.func, ast.Attribute) and node.func.attr in _FORBIDDEN_CALL_ATTRIBUTES and node not in local_checker_calls:
                if node.func.attr == "read_bytes":
                    raise ArtifactValidationError(
                        f"Generated verification file {filename} calls forbidden capability read_bytes "
                        f"at line {node.lineno} with an unproven receiver. Use no filesystem I/O. "
                        "If this is a local memory helper outside the supported ownership proof, "
                        "give its method a distinct memory-specific name and update its owned call sites."
                    )
                raise ArtifactValidationError(f"Generated verification file {filename} calls forbidden capability {node.func.attr}")
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in cocotb_module_aliases
                and node.func.attr == "start"
            ):
                raise ArtifactValidationError(
                    f"Generated test file {filename} uses obsolete cocotb API cocotb.start(); use cocotb.start_soon()"
                )
    if cocotb_required and not imported_cocotb:
        raise ArtifactValidationError(f"Generated test file {filename} does not import cocotb")
    registered_tests = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(decorator, ast.Call)
            and (
                (isinstance(decorator.func, ast.Attribute)
                 and isinstance(decorator.func.value, ast.Name)
                 and decorator.func.value.id in cocotb_module_aliases
                 and decorator.func.attr == "test")
                or (isinstance(decorator.func, ast.Name)
                    and decorator.func.id in cocotb_test_aliases)
            )
            for decorator in node.decorator_list
        )
    ]
    if cocotb_forbidden and registered_tests:
        raise ArtifactValidationError(
            f"Reference/helper file {filename} registers a cocotb test. "
            "Place executable tests in test_files as tests/test_<feature>.py "
            "and list them in the regression plan; reference_files holds "
            "reference models and utility functions without test entrypoints."
        )
    if cocotb_required and not any(isinstance(node, ast.AsyncFunctionDef) for node in registered_tests):
        raise ArtifactValidationError(
            f"Generated test file {filename} contains no executable async "
            "@cocotb.test() functions; imports, coverage declarations and "
            "comments are not test bodies. Return complete executable source "
            "now. Utility-only source belongs in reference_files as "
            "reference/<feature>_common.py and needs no coverage declaration."
        )



def validate_cocotb_phase_safety(test_contents: list[str]) -> None:
    """Reject explicit paths writing in ReadOnly, not safe mixed coroutines."""
    from multigent.verifier_tool.orchestration.phase_safety import readonly_write_errors
    for content in test_contents:
        tree = ast.parse(content, mode="exec")
        errors=readonly_write_errors(tree)
        if errors:
            raise ArtifactValidationError('Generated cocotb phase safety: '+ '; '.join(errors)+
                '. Separate the active driver from the monitor or await a positive Timer/future clock edge before writing; ReadOnly or ReadWrite alone is not a time-advance barrier.')



def resolve_dut_aliases(tree: ast.AST) -> set[str]:
    """Recognize explicit DUT aliases, without guessing signal roles by name.

    This is a presence check, not proof that a signal was exercised or checked.
    Runtime coverage and assertions remain responsible for that evidence.
    """

    aliases = {"dut"}
    functions = {
        node.name: node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assignments = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign))
    ]
    changed = True
    while changed:
        changed = False
        for assignment in assignments:
            value = assignment.value
            if not isinstance(value, (ast.Name, ast.Attribute)):
                continue
            if ast.unparse(value) not in aliases:
                continue
            targets = (
                assignment.targets if isinstance(assignment, ast.Assign)
                else [assignment.target]
            )
            for target in targets:
                if isinstance(target, (ast.Name, ast.Attribute)):
                    name = ast.unparse(target)
                    if name not in aliases:
                        aliases.add(name)
                        changed = True
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
            if not isinstance(call.func, ast.Name) or call.func.id not in functions:
                continue
            function = functions[call.func.id]
            parameters = list(function.args.posonlyargs) + list(function.args.args)
            for argument, parameter in zip(call.args, parameters):
                if isinstance(argument, (ast.Name, ast.Attribute)) and ast.unparse(argument) in aliases:
                    if parameter.arg not in aliases:
                        aliases.add(parameter.arg)
                        changed = True
            by_name = {parameter.arg: parameter for parameter in parameters}
            for keyword in call.keywords:
                if keyword.arg not in by_name:
                    continue
                if isinstance(keyword.value, (ast.Name, ast.Attribute)) and ast.unparse(keyword.value) in aliases:
                    if keyword.arg not in aliases:
                        aliases.add(keyword.arg)
                        changed = True
    return aliases



def validate_required_signal_coverage(
    test_contents: list[str], context: Mapping[str, Any]
) -> None:
    interface = context["frozen_architecture"]["interface_contract"]
    policy = context["verification_policy"]
    signals = list(interface.get("signals", []))

    referenced: set[str] = set()
    for content in test_contents:
        tree = ast.parse(content, mode="exec")
        dut_aliases = resolve_dut_aliases(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, (ast.Name, ast.Attribute))
                and ast.unparse(node.value) in dut_aliases
            ):
                referenced.add(node.attr)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[0], (ast.Name, ast.Attribute))
                and ast.unparse(node.args[0]) in dut_aliases
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                referenced.add(node.args[1].value)

    required: set[str] = set()
    if policy.get("require_completion_behavior_tests_when_defined"):
        required |= signals_with_coverage_tags(signals, {"completion"})
    if policy.get("require_error_behavior_tests_when_defined"):
        required |= signals_with_coverage_tags(signals, {"error"})

    missing = sorted(required - referenced)
    if missing:
        raise ArtifactValidationError(
            "Verifier claims readiness without referencing required role-tagged completion/error signals: "
            + ", ".join(missing)
        )
