"""Bounded AST checks for consumed classifier bins and non-vacuous witnesses.

No generated code is evaluated. These are structural dataflow checks, not proof
of a classifier's hardware semantics; independent qualification is still needed.
"""
from __future__ import annotations

import ast


def checks(function):
    for node in ast.walk(function):
        if isinstance(node, ast.Assert):
            yield node.test, node
        elif (isinstance(node, ast.If) and not node.orelse and len(node.body) == 1
              and isinstance(node.body[0], ast.Raise)
              and isinstance(node.body[0].exc, ast.Call)
              and isinstance(node.body[0].exc.func, ast.Name)
              and node.body[0].exc.func.id == "AssertionError"):
            if isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not):
                yield node.test.operand, node
            elif isinstance(node.test, ast.Compare) and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.NotIn):
                yield ast.Compare(left=node.test.left, ops=[ast.In()], comparators=node.test.comparators), node


class Flow:
    def __init__(self, function, before):
        self.function = function
        self.parents = {c: p for p in ast.walk(function) for c in ast.iter_child_nodes(p)}
        self.definitions = {}
        self.mutated = set()
        self.before = before
        for node in ast.walk(function):
            if getattr(node, "lineno", before) >= before:
                continue
            current = node
            while current in self.parents and not isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                current = self.parents[current]
            if current is not function:
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        self.definitions.setdefault(target.id, []).append((node.value, node))
                    elif isinstance(target, (ast.Tuple, ast.List)):
                        for index, item in enumerate(target.elts):
                            if isinstance(item, ast.Name):
                                value = ast.Subscript(value=node.value, slice=ast.Constant(index))
                                self.definitions.setdefault(item.id, []).append((value, node))
                    elif isinstance(target, ast.Subscript):
                        self.mutated.update(n.id for n in ast.walk(target.value) if isinstance(n, ast.Name))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {
                "add", "append", "extend", "update", "clear", "pop", "remove", "discard", "insert", "setdefault",
            }:
                self.mutated.update(n.id for n in ast.walk(node.func.value) if isinstance(n, ast.Name))
        # Mutating an alias mutates its original collection too. Do not follow
        # set/list copies here: those construct a different container.
        for _ in range(len(self.definitions)):
            expanded = set(self.mutated)
            for name in self.mutated:
                values = self.definitions.get(name, [])
                if len(values) == 1 and isinstance(values[0][0], (ast.Name, ast.Subscript)):
                    expanded.update(n.id for n in ast.walk(values[0][0]) if isinstance(n, ast.Name))
            if expanded == self.mutated:
                break
            self.mutated = expanded

    def single_definition(self, name):
        """Resolve a sequential rebind only when the latest store dominates use.

        Keep all definitions for observed flag analysis. For consumed results,
        repeated local names are normal, but a store in an optional sibling
        branch/loop/handler must not hide the earlier value. Suite-prefix
        dominance is deliberately lexical and conservative, not Python proof.
        """
        values = self.definitions.get(name, [])
        if len(values) <= 1:
            return values[0][0] if values else None
        value, statement = max(values, key=lambda pair: pair[1].lineno)
        anchors = [node for node in ast.walk(self.function)
                   if isinstance(node, ast.stmt) and node is not self.function
                   and node.lineno <= self.before <= getattr(node, 'end_lineno', node.lineno)]
        if not anchors:
            return None

        def suite_path(node):
            path = []
            while node in self.parents:
                parent = self.parents[node]
                for field, children in ast.iter_fields(parent):
                    if isinstance(children, list) and node in children:
                        path.append((id(parent), field))
                        break
                node = parent
            return tuple(reversed(path))

        # The innermost statement containing the use identifies its execution
        # suite, even inside a try body or a nested conditional.
        anchor = max(anchors, key=lambda node: len(suite_path(node)))
        definition_path, use_path = suite_path(statement), suite_path(anchor)
        if definition_path and use_path[:len(definition_path)] == definition_path:
            return value
        return None

    def resolve(self, node, seen=frozenset()):
        if isinstance(node, ast.Name) and node.id not in seen:
            value = self.single_definition(node.id)
            if value is not None:
                return self.resolve(value, seen | {node.id})
        return node

    def result(self, node, call, fields=None, seen=frozenset()):
        if node is call:
            return True
        if isinstance(node, ast.Await):
            return self.result(node.value, call, fields, seen)
        if isinstance(node, ast.Name):
            if node.id in seen or node.id in self.mutated:
                return False
            value = self.single_definition(node.id)
            return value is not None and self.result(value, call, fields, seen | {node.id})
        if isinstance(node, ast.Subscript):
            key = node.slice.value if isinstance(node.slice, ast.Constant) else None
            return (fields is None or key in fields or key == 0) and self.result(node.value, call, fields, seen)
        if isinstance(node, ast.Call):
            if (node.args and ((isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                               and node.func.value.id == "cocotb" and node.func.attr == "start_soon")
                              or (isinstance(node.func, ast.Name) and node.func.id in {"create_task", "ensure_future"}))):
                return self.result(node.args[0], call, fields, seen)
            if isinstance(node.func, ast.Name) and node.func.id in {"list", "set", "tuple", "sorted"} and len(node.args) == 1 and not node.keywords:
                return self.result(node.args[0], call, fields, seen)
            if isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
                key = node.args[0].value if isinstance(node.args[0], ast.Constant) else None
                return (fields is None or key in fields) and self.result(node.func.value, call, fields, seen)
        return False

    def bins(self, node, call, seen=frozenset()):
        """Trace pure bin unions without accepting injected or overwritten hits.

        This recognizes dataflow only. Runtime coverage still establishes which
        declared bins were observed, including loops that execute zero times.
        """
        if self.result(node, call, {"hits", "bins"}):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"set", "list", "tuple", "sorted"} and len(node.args) == 1 and not node.keywords:
            return self.bins(node.args[0], call, seen)
        if not isinstance(node, ast.Name) or node.id in seen:
            return False
        name = node.id
        seen = seen | {name}
        # Reject writes through aliases; they may inject unrelated names into
        # an otherwise legitimate aggregate. Direct pure aliases remain usable.
        aliases = {alias for alias, values in self.definitions.items()
                   if any(isinstance(value, ast.Name) and value.id == name for value, _ in values)}
        if aliases & self.mutated:
            return False
        events = []
        for event in ast.walk(self.function):
            if getattr(event, 'lineno', self.before) >= self.before:
                continue
            current = event
            while current in self.parents and not isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                current = self.parents[current]
            if current is not self.function:
                continue
            if isinstance(event, (ast.Assign, ast.AnnAssign)):
                targets = event.targets if isinstance(event, ast.Assign) else [event.target]
                if any(isinstance(target, ast.Name) and target.id == name for target in targets):
                    events.append((event.lineno, 'assign', event.value))
            elif isinstance(event, ast.AugAssign) and isinstance(event.target, ast.Name) and event.target.id == name:
                events.append((event.lineno, 'union' if isinstance(event.op, ast.BitOr) else 'invalid', event.value))
            elif isinstance(event, ast.Call) and isinstance(event.func, ast.Attribute) and isinstance(event.func.value, ast.Name) and event.func.value.id == name:
                if event.func.attr == 'update' and len(event.args) == 1 and not event.keywords:
                    events.append((event.lineno, 'union', event.args[0]))
                else:
                    events.append((event.lineno, 'invalid', event))
        initialized = has_source = False
        for _, kind, value in sorted(events, key=lambda item: item[0]):
            if kind == 'assign':
                empty = (isinstance(value, (ast.List, ast.Tuple, ast.Set)) and not value.elts)
                empty |= (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                          and value.func.id in {'set', 'list', 'tuple'} and not value.args and not value.keywords
                          and not any(isinstance(n, ast.arg) and n.arg == value.func.id
                                      or isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == value.func.id
                                      or isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == value.func.id
                                      for n in ast.walk(self.function)))
                has_source = self.bins(value, call, seen)
                initialized = empty or has_source
                if not initialized:
                    return False
            elif kind == 'union' and initialized and self.bins(value, call, seen):
                has_source = True
            else:
                return False
        return initialized and has_source

    def observed(self, node, roots, call=None, seen=frozenset()):
        if (isinstance(node, ast.Attribute) and node.attr == "value"
                and isinstance(node.value, ast.Attribute) and isinstance(node.value.value, ast.Name)
                and node.value.value.id == "dut"):
            return True
        if call is not None and self.result(node, call):
            return True
        if isinstance(node, ast.Name):
            if node.id in seen:
                return False
            values = self.definitions.get(node.id, [])
            # The separate call-argument gate proves these were runtime
            # observations at the classifier call. Their earlier producer may
            # be a driver/capture helper, but later overwrites are not evidence.
            if call is not None and node.id in roots and all(getattr(statement, "lineno", 0) < call.lineno for _, statement in values):
                return True
            if not values:
                return node.id in roots
            if len(values) == 1:
                return self.observed(values[0][0], roots, call, seen | {node.id})
            # A False-initialized flag can be set only under an observed loop or
            # condition. An unconditional True overwrite is not a witness.
            if not any(isinstance(value, ast.Constant) and value.value is False for value, _ in values):
                return False
            for value, statement in values:
                if isinstance(value, ast.Constant) and value.value is True:
                    parent = self.parents.get(statement)
                    guarded = False
                    while parent is not None:
                        condition = parent.test if isinstance(parent, ast.If) else parent.iter if isinstance(parent, (ast.For, ast.AsyncFor)) else None
                        if condition is not None and self.observed(condition, roots, call, seen | {node.id}):
                            guarded = True
                        parent = self.parents.get(parent)
                    if not guarded:
                        return False
            return True
        return any(self.observed(child, roots, call, seen) for child in ast.iter_child_nodes(node))


def required_bin(test, call, flow, names, environment):
    node = flow.resolve(test)
    if isinstance(node, ast.BoolOp):
        results = [required_bin(value, call, flow, names, environment) for value in node.values]
        return any(results) if isinstance(node.op, ast.And) else all(results)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = flow.resolve(node.operand)
        if isinstance(inner, ast.Compare) and len(inner.ops) == 1 and isinstance(inner.ops[0], ast.NotIn):
            node = ast.Compare(left=inner.left, ops=[ast.In()], comparators=inner.comparators)
        else:
            return False
    if not (isinstance(node, ast.Compare) and len(node.ops) == len(node.comparators) == 1):
        return False
    if isinstance(node.ops[0], ast.Eq):
        for observed, label in ((node.left, node.comparators[0]), (node.comparators[0], node.left)):
            label = flow.resolve(label)
            if isinstance(label, ast.Constant) and label.value in names and flow.result(observed, call, {"bin", "name"}):
                return True
        return False
    if not isinstance(node.ops[0], ast.In):
        return False
    left = flow.resolve(node.left)
    name = left.value if isinstance(left, ast.Constant) else environment.get(left.id) if isinstance(left, ast.Name) else None
    return name in names and flow.bins(node.comparators[0], call)


def positive_witness(test, flow, roots, call=None):
    node = flow.resolve(test)
    if isinstance(node, ast.BoolOp):
        results = [positive_witness(n, flow, roots, call) for n in node.values]
        return any(results) if isinstance(node.op, ast.And) else all(results)
    if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
        return flow.observed(node, roots, call)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "any" and len(node.args) == 1:
        return not isinstance(node.args[0], (ast.List, ast.Set, ast.Tuple)) and flow.observed(node.args[0], roots, call)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"bool", "int", "len"} and len(node.args) == 1:
        return flow.observed(node.args[0], roots, call)
    if not (isinstance(node, ast.Compare) and len(node.ops) == len(node.comparators) == 1):
        return False
    left, right, operator = node.left, node.comparators[0], node.ops[0]
    try:
        threshold = ast.literal_eval(flow.resolve(right))
    except (ValueError, TypeError, SyntaxError):
        try:
            threshold = ast.literal_eval(flow.resolve(left))
        except (ValueError, TypeError, SyntaxError):
            return False
        left = right
        operator = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}.get(type(operator), type(operator))()
    if not flow.observed(left, roots, call):
        return False
    if threshold is True and isinstance(operator, (ast.Eq, ast.Is)):
        return True
    if type(threshold) not in (int, float):
        return False
    return ((isinstance(operator, ast.Gt) and threshold >= 0)
            or (isinstance(operator, ast.GtE) and threshold > 0)
            or (isinstance(operator, ast.Eq) and threshold > 0)
            or (isinstance(operator, ast.NotEq) and threshold == 0))


def required_decision(test, call, flow):
    """A false boolean decision must necessarily fail this positive assertion."""
    node = flow.resolve(test)
    if node is call:
        return True
    if isinstance(node, ast.Await):
        return required_decision(node.value, call, flow)
    if isinstance(node, ast.BoolOp):
        outcomes = [required_decision(value, call, flow) for value in node.values]
        return any(outcomes) if isinstance(node.op, ast.And) else all(outcomes)
    if (isinstance(node, ast.Compare) and len(node.ops) == len(node.comparators) == 1
            and isinstance(node.ops[0], (ast.Is, ast.Eq))
            and isinstance(node.comparators[0], ast.Constant) and node.comparators[0].value is True):
        return required_decision(node.left, call, flow)
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value in {0, "passed"}:
        return flow.result(node, call)
    if isinstance(node, ast.Name):
        return flow.result(node, call)
    return False


def required_field(test, call, flow, field, seen=frozenset()):
    """Require a positive checker field, never a truthy result dictionary.

    A missing field may fail closed (get's omitted/None/False default), but
    never pass open. This is bounded structural checking, not path proof.
    """
    if isinstance(test, ast.Name):
        if test.id in seen or test.id in flow.mutated:
            return False
        value = flow.single_definition(test.id)
        return value is not None and required_field(value, call, flow, field, seen | {test.id})
    if isinstance(test, ast.BoolOp):
        outcomes = [required_field(value, call, flow, field, seen) for value in test.values]
        return any(outcomes) if isinstance(test.op, ast.And) else all(outcomes)
    if (isinstance(test, ast.Compare) and len(test.ops) == len(test.comparators) == 1
            and isinstance(test.ops[0], (ast.Is, ast.Eq))):
        for value, expected in ((test.left, test.comparators[0]), (test.comparators[0], test.left)):
            if isinstance(expected, ast.Constant) and expected.value is True:
                return required_field(value, call, flow, field, seen)
        return False
    if (isinstance(test, ast.Subscript) and isinstance(test.slice, ast.Constant)
            and test.slice.value == field):
        return flow.result(test.value, call)
    if isinstance(test, ast.Call):
        if (isinstance(test.func, ast.Name) and test.func.id == "bool"
                and len(test.args) == 1 and not test.keywords):
            return required_field(test.args[0], call, flow, field, seen)
        if (isinstance(test.func, ast.Attribute) and test.func.attr == "get"
                and len(test.args) in (1, 2) and not test.keywords
                and isinstance(test.args[0], ast.Constant) and test.args[0].value == field):
            default = test.args[1] if len(test.args) == 2 else ast.Constant(None)
            return (isinstance(default, ast.Constant) and (default.value is None or default.value is False)
                    and flow.result(test.func.value, call))
    return False


def guarded_result_bins(function, call, field):
    """Find bins whose only insertion is positively gated by this helper field.

    Only an empty, unaliased local set with literal add operations and direct
    returns is supported. Unknown mutation or an alternative insertion fails
    closed; a separate caller check must require the returned bin.
    """
    parents = {c: p for p in ast.walk(function) for c in ast.iter_child_nodes(p)}
    for guard in ast.walk(function):
        if not isinstance(guard, ast.If) or not required_field(guard.test, call, Flow(function, guard.lineno), field):
            continue
        for insertion in (n for statement in guard.body for n in ast.walk(statement)):
            if not (isinstance(insertion, ast.Call) and isinstance(insertion.func, ast.Attribute)
                    and isinstance(insertion.func.value, ast.Name) and insertion.func.attr == "add"
                    and len(insertion.args) == 1 and not insertion.keywords
                    and isinstance(insertion.args[0], ast.Constant) and isinstance(insertion.args[0].value, str)):
                continue
            name, label = insertion.func.value.id, insertion.args[0].value
            stores = [n for n in ast.walk(function) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store)]
            if len(stores) != 1:
                continue
            initialization = parents.get(stores[0])
            value = initialization.value if isinstance(initialization, (ast.Assign, ast.AnnAssign)) else None
            if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                    and value.func.id == "set" and not value.args and not value.keywords
                    and initialization.lineno < call.lineno):
                continue
            safe, occurrences, returned = True, 0, False
            for usage in (n for n in ast.walk(function) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)):
                parent = parents.get(usage)
                if isinstance(parent, ast.Return):
                    returned = True
                elif (isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name)
                      and parent.func.id == "sorted" and parent.args == [usage]
                      and not parent.keywords and isinstance(parents.get(parent), ast.Return)):
                    returned = True
                elif isinstance(parent, ast.Attribute) and parent.attr == "add":
                    add = parents.get(parent)
                    if not (isinstance(add, ast.Call) and len(add.args) == 1 and not add.keywords
                            and isinstance(add.args[0], ast.Constant) and isinstance(add.args[0].value, str)):
                        safe = False
                    elif add.args[0].value == label:
                        occurrences += 1
                else:
                    safe = False
            # Reject a return of another/fabricated collection on any path.
            for result in (n.value for n in ast.walk(function) if isinstance(n, ast.Return)):
                if not (isinstance(result, ast.Name) and result.id == name
                        or isinstance(result, ast.Call) and isinstance(result.func, ast.Name)
                        and result.func.id == "sorted" and len(result.args) == 1
                        and isinstance(result.args[0], ast.Name) and result.args[0].id == name):
                    safe = False
            if safe and returned and occurrences == 1:
                yield label
