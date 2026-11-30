"""Read-only checks for statically known reusable source/sink channel bindings."""
from __future__ import annotations

import ast
from collections.abc import Mapping

from multigent.verifier_tool.extensions.assertion_evidence import Flow


def literal_channel_binding(tree, value, interface_contract=None):
    """Resolve literals/local aliases or a pure zero-argument literal factory.

    Never execute/import generated code. Unknown dynamic bindings remain subject
    to the ordinary runtime and coverage checks; this function does not certify
    a transfer or grant a coverage hit.
    """
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    owner = parents.get(value)
    while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
        owner = parents.get(owner)
    flow = Flow(owner, value.lineno) if owner is not None else None
    parameters = {a.arg for a in ast.walk(owner.args) if isinstance(a, ast.arg)} if owner is not None else set()
    local_stores = {n.id for n in ast.walk(owner) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)} if owner is not None else set()
    from multigent.verifier_tool.extensions.authoring import _module_scenario_constants
    constants = _module_scenario_constants(parents)
    module_assignments = {}
    for statement in getattr(tree, 'body', []):
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if isinstance(target, ast.Name):
                    module_assignments.setdefault(target.id, []).append(statement.value)

    def resolve(node, seen=frozenset()):
        if isinstance(node, ast.Name):
            if node.id in seen or node.id in parameters or flow is not None and node.id in flow.mutated:
                raise ValueError('ambiguous/mutable binding')
            values = flow.definitions.get(node.id, []) if flow is not None else []
            if len(values) == 1:
                return resolve(values[0][0], seen | {node.id})
            if node.id not in local_stores and node.id in constants:
                return constants[node.id]
            # Do not guess mutable module dictionaries or unbound local names.
            raise ValueError('dynamic binding')
        if (isinstance(node,ast.Call) and isinstance(node.func,ast.Name)
                and node.func.id=='_contract_protocol_channel' and interface_contract is not None):
            accessor=node.func.id
            if (accessor in parameters or accessor in module_assignments
                    or any(isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and n.name==accessor for n in tree.body)
                    or flow is not None and accessor in flow.definitions):
                raise ValueError('shadowed pipeline accessor')
            if len(node.args)!=2 or node.keywords:
                raise ValueError('nonliteral accessor binding')
            group,name=(ast.literal_eval(arg) for arg in node.args)
            from multigent.verifier_tool.protocol.stimulus import build_protocol_stimulus_plan
            groups=build_protocol_stimulus_plan(interface_contract)['groups']
            matches=[g['channels'][name] for g in groups if g['name']==group and name in g['channels']]
            if len(matches)!=1:
                raise ValueError('unknown contract accessor binding')
            return matches[0]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.args and not node.keywords:
            if node.func.id in parameters or node.func.id in module_assignments or flow is not None and node.func.id in flow.definitions:
                raise ValueError('shadowed factory')
            functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == node.func.id]
            if len(functions) != 1:
                raise ValueError('ambiguous factory')
            function = functions[0]
            body = list(function.body)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                body.pop(0)
            if (function.decorator_list or function.args.posonlyargs or function.args.args or function.args.kwonlyargs
                    or function.args.vararg or function.args.kwarg or len(body) != 1 or not isinstance(body[0], ast.Return)):
                raise ValueError('not a literal factory')
            return ast.literal_eval(body[0].value)
        return ast.literal_eval(node)

    return resolve(value)


def literal_transfer_calls(tree, interface_contract=None):
    """Yield only exact imported APIs, not same-named generated wrappers."""
    from .source_origin import ImportedAPIs
    origins = ImportedAPIs(tree)
    allowed = {f'{module}.{name}' for module in (
        'multigent.verifier_tool', 'multigent.verifier_tool.protocol.stimulus.cocotb',
        'multigent.verifier_tool.protocol.components.ready_valid.driver')
        for name in ('drive_protocol_transfers', 'collect_protocol_transfers')}
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        origin = origins.resolve(call.func, call)
        if origin not in allowed:
            continue
        values = [k.value for k in call.keywords if k.arg == 'channel']
        value = values[0] if len(values) == 1 else call.args[2] if len(call.args) > 2 and not values else None
        if value is None:
            continue
        try:
            binding = literal_channel_binding(tree, value, interface_contract)
        except (ValueError, TypeError, SyntaxError, RecursionError):
            continue
        yield call, origin.rsplit('.', 1)[-1], binding


def invalid_transfer_bindings(tree, source_index, interface_contract=None):
    metadata = {s['name']: s for s in (interface_contract or {}).get('signals', []) if isinstance(s, Mapping) and s.get('name')}
    directions = {name: spec.get('direction') for name, spec in metadata.items()}
    errors = []
    for call, api, binding in literal_transfer_calls(tree,interface_contract):
        problems = []
        source = api == 'drive_protocol_transfers'
        expected = 'input' if source else 'output'
        if not isinstance(binding, Mapping):
            problems.append('channel must be a mapping')
        else:
            if binding.get('direction') != expected:
                problems.append(f"channel['direction'] must be {expected!r}")
            fields = binding.get('fields', {})
            if not isinstance(fields, Mapping) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in fields.items()):
                problems.append("channel['fields'] must map logical field names to exact public signal names, not a list")
                fields = {}
            valid_meta = metadata.get(binding.get('valid')) if isinstance(binding.get('valid'), str) else None
            if valid_meta and valid_meta.get('channel') is not None and valid_meta.get('role') == 'valid':
                expected_ready = {name for name, spec in metadata.items()
                                  if spec.get('channel') == valid_meta['channel'] and spec.get('role') == 'ready'}
                if expected_ready and (not isinstance(binding.get('ready'), str) or binding.get('ready') not in expected_ready):
                    problems.append(f"channel['ready'] must preserve the frozen channel binding {sorted(expected_ready)}; None cannot bypass backpressure")
            for role, signal, direction in [('valid', binding.get('valid'), expected), ('ready', binding.get('ready'), 'output' if source else 'input')]:
                if role == 'ready' and signal in (None, ''):
                    continue
                if not isinstance(signal, str) or not signal.isidentifier():
                    problems.append(f'channel[{role!r}] must be a public signal name')
                elif directions and directions.get(signal) != direction:
                    problems.append(f'channel[{role!r}]={signal!r} must bind a DUT-{direction} signal')
            for signal in fields.values():
                if not signal.isidentifier() or directions and directions.get(signal) != expected:
                    problems.append(f'field signal {signal!r} must bind a DUT-{expected} public signal')
        if problems:
            errors.append(f"Reusable protocol transfer binding is invalid for {api!r}; source={source_index}, line={call.lineno}: " + '; '.join(problems))
    return errors
