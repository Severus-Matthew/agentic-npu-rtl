"""Small, read-only import-origin proof for Python API checks.

Unknown bindings are deliberately unresolved. A familiar spelling, an attribute
suffix or a helper parameter name never establishes a third-party API identity.
"""
from __future__ import annotations

import ast


def _body_nodes(scope):
    """Lambda.body is one expression; statement scopes contain a list."""
    body = getattr(scope, 'body', [])
    return [body] if isinstance(body, ast.AST) else body


def statement_suite(statement, parents):
    '''Return the lexical statement list containing a statement.'''
    parent = parents.get(statement)
    if parent is not None:
        for _, siblings in ast.iter_fields(parent):
            if isinstance(siblings, list) and statement in siblings:
                return siblings
    return ()


class ImportedAPIs:
    def __init__(self, tree: ast.AST):
        self.tree = tree
        self.parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        self.cache = {}

    def _bindings(self, scope):
        if scope in self.cache:
            return self.cache[scope]
        bindings = {}
        direct = set(_body_nodes(scope))

        def bind(name, origin=None):
            bindings.setdefault(name, []).append(origin)

        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for arg in ast.walk(scope.args):
                if isinstance(arg, ast.arg):
                    bind(arg.arg)

        def visit(node):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bind(node.name)
                return
            if isinstance(node, ast.Lambda):
                return
            if isinstance(node, ast.Import):
                for item in node.names:
                    bind(item.asname or item.name.split('.')[0],
                         (item.name if item.asname else item.name.split('.')[0]) if node in direct else None)
                return
            if isinstance(node, ast.ImportFrom):
                for item in node.names:
                    if item.name != '*':
                        bind(item.asname or item.name,
                             f'{node.module}.{item.name}' if node in direct and not node.level else None)
                    else:
                        bindings['*'] = [None]
                return
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                bind(node.id)
            if isinstance(node, ast.ExceptHandler) and node.name:
                bind(node.name)
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                for name in node.names:
                    bind(name)
            for child in ast.iter_child_nodes(node):
                visit(child)

        for statement in _body_nodes(scope):
            visit(statement)
        self.cache[scope] = bindings
        return bindings

    def resolve(self, expression: ast.AST, at: ast.AST) -> str | None:
        parts = []
        while isinstance(expression, ast.Attribute):
            parts.append(expression.attr)
            expression = expression.value
        if not isinstance(expression, ast.Name):
            return None
        root = expression.id
        current = at
        inside_function = False
        while current is not None:
            if isinstance(current, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                if not (inside_function and isinstance(current, ast.ClassDef)):
                    bindings = self._bindings(current)
                    if '*' in bindings:
                        return None
                    if root in bindings:
                        origins = bindings[root]
                        if origins[0] is None or any(origin != origins[0] for origin in origins):
                            return None
                        result = '.'.join([origins[0], *reversed(parts)])
                        # A namespace mutated by the candidate no longer proves
                        # the imported function identity.
                        for node in ast.walk(self.tree):
                            if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
                                base = node
                                while isinstance(base, ast.Attribute):
                                    base = base.value
                                if isinstance(base, ast.Name) and base.id == root:
                                    return None
                        return result
                inside_function |= isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            current = self.parents.get(current)
        if root in {'getattr', 'setattr', 'hasattr', 'delattr', 'enumerate', 'list', 'tuple', 'int', 'bool', 'str', 'float', 'dict', 'len'}:
            return '.'.join(['builtins', root, *reversed(parts)])
        return None

    def local_function(self, expression: ast.AST, at: ast.AST):
        """Resolve a bare call only to one unshadowed, undecorated definition."""
        if not isinstance(expression, ast.Name):
            return None
        current, inside_function = at, False
        while current is not None:
            if isinstance(current, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                if not (inside_function and isinstance(current, ast.ClassDef)):
                    bindings = self._bindings(current)
                    if '*' in bindings:
                        return None
                    if expression.id in bindings:
                        candidates = [node for node in _body_nodes(current)
                                      if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                                      and node.name == expression.id and not node.decorator_list]
                        return candidates[0] if len(bindings[expression.id]) == len(candidates) == 1 else None
                inside_function |= isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            current = self.parents.get(current)
        return None


def capture_api(origin: str | None) -> str | None:
    exports = {
        'multigent.verifier_tool': {'capture_public_port_trace', 'capture_protocol_event_trace', 'capture_protocol_event_traces'},
        'multigent.verifier_tool.protocol.evidence': {'capture_protocol_event_trace', 'capture_protocol_event_traces'},
        'multigent.verifier_tool.orchestration.evidence': {'capture_public_port_trace'},
    }
    module, _, name = (origin or '').rpartition('.')
    return name if name in exports.get(module, set()) else None
