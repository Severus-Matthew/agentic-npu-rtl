"""Bounded checks for unambiguously invalid Python reflection calls, no eval."""
from __future__ import annotations

import ast
from functools import lru_cache
from importlib.util import resolve_name
from pathlib import Path


_TOOL_PACKAGE = 'multigent.verifier_tool'
_TOOL_ROOT = Path(__file__).resolve().parents[1]


def _module_path(module: str) -> Path | None:
    parts = module.split('.')[2:]
    path = _TOOL_ROOT.joinpath(*parts)
    if path.with_suffix('.py').is_file():
        return path.with_suffix('.py')
    if (path / '__init__.py').is_file():
        return path / '__init__.py'
    return path if path.is_dir() else None  # Python namespace packages are legal.


def _compatibility_module(tree: ast.Module, path: Path) -> Path | None:
    """Resolve a tool-owned module consisting solely of a sys.modules alias."""
    body = tree.body[1:] if ast.get_docstring(tree) is not None else tree.body
    match body:
        case [
            ast.Import(names=[ast.alias(name="sys", asname=None)]),
            ast.ImportFrom(names=[ast.alias() as imported]) as statement,
            ast.Assign(targets=[ast.Subscript(
                value=ast.Attribute(value=ast.Name(id="sys"), attr="modules"),
                slice=ast.Name(id="__name__"),
            )], value=ast.Name(id=local_name)),
        ] if (imported.asname or imported.name) == local_name:
            package = ".".join((_TOOL_PACKAGE, *path.relative_to(_TOOL_ROOT).parts[:-1]))
            module = "." * statement.level + (statement.module or "")
            if statement.level and not statement.module:
                module += imported.name
            else:
                module += "." + imported.name
            try:
                target = resolve_name(module, package)
            except ImportError:
                return None
            if target.startswith(_TOOL_PACKAGE + "."):
                return _module_path(target)
    return None


def _declared_bindings(path: Path, visited: frozenset[Path]) -> tuple[frozenset[str], bool]:
    if path.is_dir():
        return frozenset(), False
    if path in visited:
        return frozenset(), True  # A circular alias has no statically known exports.
    tree = ast.parse(path.read_text(encoding='utf-8'))
    target = _compatibility_module(tree, path)
    if target is not None:
        return _declared_bindings(target, visited | {path})
    names: set[str] = set()
    pending = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            continue  # Function/class-local names are not module exports.
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(alias.name == '*' for alias in node.names):
                return frozenset(names), True  # Unknown star re-exports: defer.
            names.update(alias.asname or (alias.name.split('.')[0] if isinstance(node, ast.Import)
                                         else alias.name) for alias in node.names)
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name))
        pending.extend(ast.iter_child_nodes(node))
    return frozenset(names), '__getattr__' in names


@lru_cache(maxsize=256)
def _module_bindings(path: Path) -> tuple[frozenset[str], bool]:
    """Overapproximate possible module exports; never execute generated imports."""
    return _declared_bindings(path, frozenset())


def invalid_tool_imports(tree: ast.AST, filename: str) -> list[str]:
    """Reject only demonstrably missing local tool modules/exports.

    No mandatory imports, third-party probing, candidate execution or heuristic
    semantic approval. Optional import fallbacks and type-only imports defer to
    runtime. The public facade's actual lazy export registry is authoritative.
    """
    from multigent.verifier_tool import _EXPORTS

    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    errors = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        ancestor = parents.get(node)
        guarded = False
        while ancestor is not None:
            if isinstance(ancestor, (ast.Try, ast.TryStar)):
                for handler in ancestor.handlers:
                    caught = {n.id for n in ast.walk(handler.type) if isinstance(n, ast.Name)} if handler.type else {'BaseException'}
                    guarded |= bool(caught & {'ImportError', 'ModuleNotFoundError', 'Exception', 'BaseException'})
            if isinstance(ancestor, ast.If):
                guarded |= any(isinstance(n, (ast.Name, ast.Attribute))
                               and (n.id if isinstance(n, ast.Name) else n.attr) == 'TYPE_CHECKING'
                               for n in ast.walk(ancestor.test))
            ancestor = parents.get(ancestor)
        if guarded or (isinstance(node, ast.ImportFrom) and node.level):
            continue
        modules = [(alias.name, []) for alias in node.names] if isinstance(node, ast.Import) else [
            (node.module or '', [a.name for a in node.names if a.name != '*'])]
        for module, symbols in modules:
            if module != _TOOL_PACKAGE and not module.startswith(_TOOL_PACKAGE + '.'):
                continue
            path = _module_path(module)
            missing = []
            if path is not None:
                names, dynamic = _module_bindings(path)
                if module == _TOOL_PACKAGE:
                    names, dynamic = names | _EXPORTS.keys(), False
                missing = [name for name in symbols if name not in names and not dynamic
                           and _module_path(module + '.' + name) is None]
            if path is None or missing:
                detail = f'module {module!r} does not exist' if path is None else f'{module!r} has no declared export(s) {missing!r}'
                public = [name for name in (symbols if path is None else missing) if name in _EXPORTS]
                hint = (' Use the public API: from multigent.verifier_tool import ' + ', '.join(public) + '.') if public else ' Use an existing documented module/export; do not invent an internal import path.'
                errors.append(f'Invalid verifier_tool import in {filename}, line={node.lineno}: {detail}.{hint}')
    return errors


def render_tool_import_guidance() -> str:
    return '''PUBLIC VERIFIER TOOL IMPORTS
Use the public facade for these optional helpers when your implementation uses them:
from multigent.verifier_tool import OperationSolverDAG, SolverDAGError, SolverTargetResult, record_solver_fallback
from multigent.verifier_tool import contract_coverage, capture_public_port_trace
Import only helpers you use. These are real exports, not one submodule per helper.
Do not guess internal module paths. A missing module/export receives deterministic
feedback before simulation; third-party and generated local imports are not
required to match this list. Keep @contract_coverage() imported before each
@cocotb.test() definition that uses it, including lifecycle tests and repairs.
The example imports do not implement or verify any operation by themselves.'''


def invalid_reflection_calls(tree: ast.AST, source_index: int) -> list[str]:
    from .source_origin import ImportedAPIs
    signatures = {'getattr': (2, 3), 'setattr': (3,), 'hasattr': (2,), 'delattr': (2,)}
    origins = ImportedAPIs(tree)
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    errors = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        origin = origins.resolve(call.func, call)
        if origin not in {f'builtins.{name}' for name in signatures}:
            continue
        if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
            continue  # Dynamic unpacking needs runtime checks, not guessed values.
        name = origin.rsplit('.', 1)[-1]
        if call.keywords or len(call.args) not in signatures[name]:
            errors.append(f'Invalid Python reflection call {name!r} at source={source_index}, line={call.lineno}: '
                          f'requires positional argument count {signatures[name]}, got {len(call.args)} with {len(call.keywords)} keyword(s). '
                          'Use getattr(dut, port_name).value for signal-handle access; setattr(obj, name, value) mutates an attribute and returns None.')
        elif name in {'setattr', 'delattr'} and isinstance(parents.get(call), (ast.Attribute, ast.Subscript)):
            errors.append(f'Invalid Python reflection call {name!r} at source={source_index}, line={call.lineno}: '
                          f'{name} returns None, not a signal handle. Use getattr(dut, port_name).value for handle access.')
    return errors
