"""Bounded explicit-control-flow checks for writes after Cocotb ReadOnly.

This is not a scheduling proof for arbitrary Python or imported helpers. Known
positive time advances clear ReadOnly; opaque awaits make the phase unknown.
Only definitely unsafe writes are blockers. Ambiguous paths require runtime
evidence rather than a presumed scheduling violation.
"""
from __future__ import annotations

import ast


def readonly_write_errors(tree: ast.AST) -> list[str]:
    from .source_origin import ImportedAPIs, capture_api
    origins = ImportedAPIs(tree)
    errors: set[str] = set()
    kinds = ('normal', 'break', 'continue', 'return', 'raise')
    triggers={'ReadOnly','ReadWrite','RisingEdge','FallingEdge','Edge','ValueChange','NextTimeStep','Timer','ClockCycles'}
    def trigger_name(call):
        origin = origins.resolve(call.func, call)
        if origin and origin.startswith('cocotb.triggers.'):
            name = origin.rsplit('.', 1)[-1]
            return name if name in triggers else ''
        return ''

    def flow(normal=()):
        return {kind: set(normal) if kind == 'normal' else set() for kind in kinds}

    def merge(*items):
        return {kind: set().union(*(item[kind] for item in items)) for kind in kinds}

    def positive(node):
        return isinstance(node, ast.Constant) and type(node.value) in (int, float) and node.value > 0

    def expression(node, states):
        if node is None:
            return set(states)
        if isinstance(node, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return set(states)
        if isinstance(node,ast.IfExp):
            states=expression(node.test,states)
            return expression(node.body,states) | expression(node.orelse,states)
        if isinstance(node,ast.BoolOp):
            possible=set(states)
            for value in node.values:
                states=expression(value,states)
                possible.update(states)
            return possible
        if isinstance(node, ast.Await):
            states = expression(node.value, states)
            call = node.value
            if isinstance(call, ast.Call):
                if capture_api(origins.resolve(call.func, call)) is not None:
                    return {False} if states else set()
                name = trigger_name(call)
                if name == 'ReadOnly':
                    return {True} if states else set()
                if name in {'RisingEdge', 'FallingEdge', 'Edge', 'ValueChange', 'NextTimeStep'}:
                    return {False} if states else set()
                if name == 'Timer':
                    delay = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg in {'time', 'delay'}), None)
                    if positive(delay):
                        return {False} if states else set()
                if name == 'ClockCycles' and len(call.args) >= 2 and positive(call.args[1]):
                    return {False} if states else set()
            # An opaque helper may itself advance time or return from ReadOnly.
            # Unknown is not proof of either a safe boundary or a phase error.
            return {None} if states else set()
        for child in ast.iter_child_nodes(node):
            states = expression(child, states)
        return set(states)

    def writes_dut(target):
        if isinstance(target, (ast.Tuple, ast.List)):
            return any(writes_dut(item) for item in target.elts)
        if not isinstance(target, ast.Attribute) or target.attr != 'value':
            return False
        value = target.value
        return (isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == 'dut') or (
            isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == 'getattr'
            and value.args and isinstance(value.args[0], ast.Name) and value.args[0].id == 'dut')

    def block(statements, incoming, owner):
        output = flow(incoming)
        for statement in statements:
            if not output['normal']:
                break
            current = single(statement, output['normal'], owner)
            for kind in kinds[1:]:
                output[kind].update(current[kind])
            output['normal'] = current['normal']
        return output

    def single(node, incoming, owner):
        states = set(incoming)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return flow(states)
        if isinstance(node, ast.If):
            states = expression(node.test, states)
            if isinstance(node.test, ast.Constant):
                return block(node.body if node.test.value else node.orelse, states, owner)
            return merge(block(node.body, states, owner), block(node.orelse, states, owner))
        if isinstance(node, ast.Match):
            states=expression(node.subject,states)
            return merge(flow(states),*(block(case.body,expression(case.guard,states),owner) for case in node.cases))
        if isinstance(node, (ast.For, ast.While, ast.AsyncFor)):
            states = expression(node.test if isinstance(node, ast.While) else node.iter, states)
            head = set(states)
            # The state lattice has only two elements; a fixed point needs at
            # most two additions. Re-run to check writes on loop re-entry.
            while True:
                body = block(node.body, head, owner)
                next_head = head | body['normal'] | body['continue']
                if next_head == head:
                    break
                head = next_head
            other = block(node.orelse, head, owner)
            result = flow(body['break'] | other['normal'])
            result['return'] = body['return'] | other['return']
            result['raise'] = body['raise'] | other['raise']
            return result
        if isinstance(node, (ast.Try, ast.TryStar)):
            body = block(node.body, states, owner)
            other = block(node.orelse, body['normal'], owner)
            # Any statement may raise; a handler may therefore enter from a
            # ReadOnly point inside the body, not just its normal exit.
            possible_ro = any(isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
                              and trigger_name(n.value)=='ReadOnly'
                              for n in ast.walk(node))
            handled = [block(h.body, states | ({True} if possible_ro else set()), owner) for h in node.handlers]
            result = merge(body, other, *handled)
            result['normal'] = other['normal'] | set().union(*(h['normal'] for h in handled))
            if node.finalbody:
                final = flow()
                for kind in kinds:
                    part = block(node.finalbody, result[kind], owner)
                    final[kind].update(part['normal'])
                    for escaped in kinds[1:]:
                        final[escaped].update(part[escaped])
                result = final
            return result
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                states = expression(item.context_expr, states)
            return block(node.body, states, owner)
        if isinstance(node, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
            states = expression(getattr(node, 'value', getattr(node, 'exc', None)), states)
            result = flow()
            result[{ast.Return:'return', ast.Raise:'raise', ast.Break:'break', ast.Continue:'continue'}[type(node)]] = states
            return result
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            states = expression(node.value, states)
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if states == {True} and any(writes_dut(target) for target in targets):
                errors.add(f'{owner}:{node.lineno}: writes during the ReadOnly phase without a proven future writable boundary')
            return flow(states)
        return flow(expression(node, states))

    for function in (node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)):
        block(function.body, {False}, function.name)
    return sorted(errors)
