"""Correlate a missing APB completion with independently observed public edges."""

from __future__ import annotations

import ast
from collections import deque
import linecache
import re

from ....orchestration.source_origin import ImportedAPIs, statement_suite


COMPLETION_MISS = r"\bno (?:destination )?completion observed\b"
_ACCEPTED = (1, 1, 1)
_CLEARED = (0, 0, 1)


def _bindings(interface):
    ports = {str(port.get("name", "")).casefold(): port for port in interface.get("signals", ())}
    for name, select in ports.items():
        if not name.endswith("psel") or select.get("direction") != "output":
            continue
        prefix = name[:-len("psel")]
        clock, enable, ready = (ports.get(prefix + suffix, {}) for suffix in ("pclk", "penable", "pready"))
        reset_names = {prefix + "presetn", prefix.removesuffix("apb_") + "presetn"}
        resets = [ports[reset_name] for reset_name in reset_names if reset_name in ports]
        if len(resets) != 1:
            continue
        reset, = resets
        if (clock.get("role") == "clock" and clock.get("direction") == "input"
                and reset.get("direction") in {"input", "output"}
                and enable.get("direction") == "output" and ready.get("direction") == "input"):
            yield tuple(port["name"] for port in (clock, reset, select, enable, ready))


def _failed_trace(frame):
    """Read the local trace explicitly passed to the failed checker assignment."""
    try:
        tree = ast.parse("".join(linecache.getlines(frame.tb_frame.f_code.co_filename)))
    except SyntaxError:
        return None
    assertion = next((node for node in ast.walk(tree) if isinstance(node, ast.Assert)
                      and node.lineno == frame.tb_lineno), None)
    if assertion is None:
        return None
    predicate = assertion.test
    if (isinstance(predicate, ast.Compare) and len(predicate.ops) == 1
            and isinstance(predicate.ops[0], ast.Is) and isinstance(predicate.comparators[0], ast.Constant)
            and predicate.comparators[0].value is True):
        predicate = predicate.left
    if not isinstance(predicate, ast.Name):
        return None
    suite = statement_suite(assertion, ImportedAPIs(tree).parents)
    if not suite:
        return None
    index = suite.index(assertion)
    if index == 0 or not isinstance(assignment := suite[index - 1], ast.Assign):
        return None
    target, *rest = assignment.targets
    if isinstance(target, ast.Tuple) and target.elts:
        target = target.elts[0]
    if rest or not isinstance(target, ast.Name) or target.id != predicate.id:
        return None
    call = assignment.value
    if not isinstance(call, ast.Call) or len(call.args) < 2:
        return None
    cycles, events = call.args[:2]
    for subscript, key in ((cycles, "cycle_trace"), (events, "transaction_trace")):
        if (not isinstance(subscript, ast.Subscript) or not isinstance(subscript.value, ast.Name)
                or not isinstance(subscript.slice, ast.Constant) or subscript.slice.value != key):
            return None
    if cycles.value.id != events.value.id:
        return None
    trace = frame.tb_frame.f_locals.get(cycles.value.id)
    if type(trace) is dict and type(trace.get("cycle_trace")) is list and type(trace.get("transaction_trace")) is list:
        return trace
    return None


class APBCompletionDiagnostics:
    """Keep a bounded history of manager-side completions that clear at the edge."""

    def __init__(self, interface):
        self.bindings = tuple(_bindings(interface))
        self.edges = {binding[0]: deque(maxlen=8) for binding in self.bindings}
        self.accepted = dict.fromkeys(self.edges, 0)

    def start(self, dut):
        tasks = []
        for binding in self.bindings:
            handles = [getattr(dut, name, None) for name in binding]
            if all(handle is not None for handle in handles):
                tasks.extend(self._watch_binding(binding, handles))
        return tasks

    def _watch_binding(self, binding, handles):
        import cocotb
        from cocotb.triggers import ReadOnly, ValueChange
        from cocotb.utils import get_sim_time

        before = None
        observed_at = None
        clock, _, *pins = binding
        edges = self.edges[clock]

        async def observe_change(handle):
            nonlocal before, observed_at
            while True:
                await ValueChange(handle)
                await ReadOnly()
                step = get_sim_time()
                if step == observed_at:
                    continue
                observed_at = step
                try:
                    after = tuple(int(pin.value) for pin in handles)
                except ValueError:  # An unresolved bit leaves the edge without evidence.
                    before = None
                    continue
                if after[1] == 0:
                    edges.clear()
                    self.accepted[clock] = 0
                elif before == (0, 1, *_ACCEPTED) and after[:2] == (1, 1):
                    self.accepted[clock] += 1
                    if after[2:] == _CLEARED:
                        edges.append((int(get_sim_time(unit="ps")), dict(zip(pins, before[2:]))))
                before = after

        return [cocotb.start_soon(observe_change(handle)) for handle in handles]

    def acceptance_evidence(self):
        """Report independent observed transfers without adopting the authored trace."""
        return [
            {
                "protocol": "APB",
                "clock": clock,
                "reset": reset,
                "public_acceptance_ports": list(pins),
                "observed_accepting_edges": self.accepted[clock],
                "scope": "this test since the latest observed reset",
                "sampling": "settled public signals before the accepting rising edge",
            }
            for clock, reset, *pins in self.bindings if self.accepted[clock]
        ]

    def failure_evidence(self, frame, detail):
        if not any(self.edges.values()) or re.search(COMPLETION_MISS, detail, re.IGNORECASE) is None:
            return None
        trace = _failed_trace(frame)
        if trace is None:
            return None
        matching = []
        edges = ((clock, edge_ps, before_edge) for clock, history in self.edges.items() for edge_ps, before_edge in history)
        for clock, edge_ps, before_edge in edges:
            cycle_ns = edge_ps // 1000
            rows = [row for row in trace["cycle_trace"] if type(row) is dict
                    and row.get("domain") == clock and row.get("time_ns") == cycle_ns]
            if len(rows) != 1 or type(signals := rows[0].get("signals")) is not dict:
                continue
            if tuple(signals.get(pin) for pin in before_edge) == _CLEARED and not any(
                    type(event) is dict and event.get("domain") == clock and event.get("time_ns") == cycle_ns
                    and type(event_signals := event.get("signals")) is dict
                    and tuple(event_signals.get(pin) for pin in before_edge) == _ACCEPTED
                    for event in trace["transaction_trace"]):
                matching.append({"kind": "apb_completion_post_edge_sample", "clock": clock,
                                 "edge_ps": edge_ps, "before_edge": before_edge,
                                 "tb_sample": {pin: signals[pin] for pin in before_edge}})
        if len(matching) == 1:
            return matching[0]
        return None
