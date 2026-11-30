"""Comment-only provenance for assertions with unambiguous contract bindings.

Never create a checker, expectation, witness or coverage credit. Unknown or
ambiguous assertions keep the ordinary missing-annotation diagnostic.
"""
from __future__ import annotations

import ast
import re
from collections.abc import Mapping

from .assertion_evidence import Flow, required_decision


def annotate_bound_assertions(
    source: str, *, assertions: Mapping[str, tuple[str, str]],
    configuration_parameters: frozenset[str] = frozenset(),
) -> str:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    definitions = {}
    overrides = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            definitions.setdefault(node.name, []).append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            overrides.update(n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            overrides.update(n.asname or n.name.split('.')[0] for n in node.names)
        elif isinstance(node, ast.ClassDef):
            overrides.add(node.name)
    bound = {name: value for name, value in assertions.items()
             if len(definitions.get(name, [])) == 1 and name not in overrides
             and value[0] in {"protocol", "lifecycle", "operation"}}
    lines = source.splitlines(keepends=True)
    insertions = {}
    for assertion in (n for n in ast.walk(tree) if isinstance(n, ast.Assert)):
        # Do not relabel an existing claim, even if malformed or unknown.
        prior = lines[assertion.lineno - 2].strip() if assertion.lineno > 1 else ""
        if re.match(r"#.*\bASSERTION\b", prior):
            continue
        # Inserting a line above an inline assert would annotate the wrong stmt.
        prefix = lines[assertion.lineno - 1][:assertion.col_offset]
        if prefix.strip():
            continue
        function = parents.get(assertion)
        while function is not None and not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = parents.get(function)
        if function is None:
            continue
        local_names = {a.arg for a in [*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs]}
        local_names.update(n.id for n in ast.walk(function) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
        flow = Flow(function, assertion.lineno)
        identities = {bound[n.func.id] for n in ast.walk(function)
                      if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                      and n.func.id in bound and n.func.id not in local_names
                      and required_decision(assertion.test, n, flow)}
        if function in definitions.get(function.name, []) and function.name in bound:
            identities.add(bound[function.name])
        if len(identities) == 1:
            domain, identity = next(iter(identities))
        elif identities:
            continue
        else:
            # Pure numeric/configuration guards are not RTL feature evidence.
            names = {n.id for n in ast.walk(assertion.test) if isinstance(n, ast.Name)}
            parameters = {a.arg for a in [*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs]}
            assigned = {n.id for n in ast.walk(function) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
            forbidden = (ast.Call, ast.Attribute, ast.Subscript, ast.Lambda, ast.NamedExpr,
                         ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
            if (not names or not names <= parameters & configuration_parameters or names & assigned
                    or any(isinstance(n, forbidden) for n in ast.walk(assertion.test))):
                continue
            domain, identity = "protocol", "verifier.configuration_precondition"
        kind = "LLM-GENERATED OPERATION" if domain == "operation" else "PROTOCOL"
        newline = "\r\n" if lines[assertion.lineno - 1].endswith("\r\n") else "\n"
        insertions[assertion.lineno - 1] = prefix + f"# {kind} ASSERTION [{identity}]" + newline
    normalized = "".join(insertions.get(index, "") + line for index, line in enumerate(lines))
    if ast.dump(tree, include_attributes=False) != ast.dump(ast.parse(normalized), include_attributes=False):
        raise ValueError("Assertion annotation unexpectedly changed executable Python")
    return normalized
