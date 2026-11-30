"""Execute an LLM-authored Z3 DAG; do not infer arithmetic from Python code.

The author owns correspondence to the frozen contract, legal input constraints,
named intermediate expressions and bin predicates. This helper executes that
model, extracts input values, and requires independent concrete replay before
returning usable stimulus. Nothing here awards runtime coverage or proves that
the authored model faithfully represents the contract.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from inspect import signature
from typing import Any, Callable, Mapping, Sequence

import z3


class SolverDAGError(ValueError):
    """A supplied model, assignment or concrete replay is malformed."""


@dataclass(frozen=True)
class SolverTargetResult:
    status: str
    target: str
    model_scope: str
    reason: str
    inputs: Mapping[str, Any] = field(default_factory=dict)
    stimulus: Any = None
    attempts: int = 0


def _positive_integer(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SolverDAGError(f"{name} must be a positive integer")


def _concrete(expression: z3.ExprRef) -> Any:
    value = z3.simplify(expression)
    if z3.is_true(value) or z3.is_false(value):
        return z3.is_true(value)
    if z3.is_int_value(value) or z3.is_bv_value(value):
        return value.as_long()
    if z3.is_rational_value(value):
        # Preserve exactness, including in diagnostic traces (no float rounding).
        return str(value)
    raise SolverDAGError(f"Expression did not reduce to a concrete value: {value}")


class OperationSolverDAG:
    """Explicit scalar input bindings and already-connected native Z3 stages.

    Flatten tensors into named scalar input symbols in contract order, and
    decode the assignment back to logical tensors before using the adapter.
    Int inputs represent mathematical signed/raw integer values; BitVec inputs
    produce unsigned raw words and need an explicit signed decoder if required.
    Auxiliary Int/Real/BitVec symbols may describe a relaxation, but cannot be
    treated as concrete DUT operands or as an exact runtime classifier.
    """

    def __init__(
        self, *, inputs: Mapping[str, z3.ExprRef],
        stages: Mapping[str, z3.ExprRef],
        constraints: Sequence[z3.BoolRef], bins: Mapping[str, z3.BoolRef],
        semantics: str, model_scope: str = "exact",
        auxiliary: Mapping[str, z3.ExprRef] | None = None,
    ) -> None:
        if model_scope not in {"exact", "overapproximation", "search_subset"}:
            raise SolverDAGError("Unknown model_scope")
        if not isinstance(semantics, str) or not semantics.strip():
            raise SolverDAGError("Describe contract correspondence and model scope")
        self.inputs = dict(inputs)
        self.stages = dict(stages)
        self.constraints = tuple(constraints)
        self.bins = dict(bins)
        self.auxiliary = dict(auxiliary or {})
        self.model_scope = model_scope
        self.semantics = semantics
        if not self.inputs or not self.bins or not self.constraints:
            raise SolverDAGError("Declare inputs, legal constraints and target bins")
        for group in (self.inputs, self.stages, self.bins, self.auxiliary):
            if any(not isinstance(k, str) or not k for k in group):
                raise SolverDAGError("DAG names must be nonempty strings")
        symbols = list(self.inputs.values()) + list(self.auxiliary.values())
        if any(not isinstance(s, z3.ExprRef) or not z3.is_const(s)
               or s.decl().kind() != z3.Z3_OP_UNINTERPRETED for s in symbols):
            raise SolverDAGError("Inputs/auxiliary must be distinct scalar Z3 symbols")
        if len({s.get_id() for s in symbols}) != len(symbols):
            raise SolverDAGError("Input/auxiliary symbols must not alias")
        if set(self.inputs) & set(self.auxiliary):
            raise SolverDAGError("Input and auxiliary names must be distinct")
        if any(not (z3.is_int(s) or z3.is_bool(s) or z3.is_bv(s))
               for s in self.inputs.values()):
            raise SolverDAGError("DUT input symbols must be Int, Bool or BitVec")
        if model_scope == "exact" and self.auxiliary:
            raise SolverDAGError(
                "Exact DAG stages must derive from the DUT inputs as connected Z3 expressions. "
                "A fresh intermediate Int/BitVec is not an input-derived expression in this ABI. "
                "Use native expressions (including If for piecewise selection), or explicitly "
                "justify a non-exact model_scope with auxiliary symbols and independent replay; "
                "that scope is not an exact runtime classifier.")
        expressions = [*self.stages.values(), *self.constraints, *self.bins.values()]
        if any(not isinstance(e, z3.ExprRef) for e in expressions):
            raise SolverDAGError("Stages and predicates must be explicit Z3 expressions")
        if any(not z3.is_bool(e) for e in (*self.constraints, *self.bins.values())):
            raise SolverDAGError("Legal constraints and bin predicates must be Boolean")
        declared = {s.get_id() for s in symbols}
        # Traverse the expression DAG, not its exponentially expanded tree.
        # Shared reductions/If branches must be checked once across ALL roots.
        # The same pass retains variable and opaque-expression validation.
        pending = list(expressions)
        seen: set[int] = set()
        while pending:
            e = pending.pop()
            if e.get_id() in seen:
                continue
            seen.add(e.get_id())
            if not z3.is_app(e):
                raise SolverDAGError("Quantified/opaque DAG expressions are unsupported")
            if e.decl().kind() == z3.Z3_OP_UNINTERPRETED:
                if e.num_args():
                    raise SolverDAGError("An uninterpreted function is not an arithmetic model")
                if e.get_id() not in declared:
                    raise SolverDAGError(
                        f"DAG references an undeclared input/auxiliary symbol {str(e)!r}. "
                        "Declare real operands in inputs and connect derived stages as expressions; "
                        "do not turn an intermediate into an unconstrained DUT operand.")
            pending.extend(e.children())

    def _substitutions(self, values: Mapping[str, Any]) -> list[tuple]:
        if set(values) != set(self.inputs):
            raise SolverDAGError("Concrete assignment must bind every DUT input exactly")
        pairs = []
        for name, symbol in self.inputs.items():
            value = values[name]
            if z3.is_bool(symbol):
                if not isinstance(value, bool):
                    raise SolverDAGError(f"{name} needs a Boolean value")
                literal = z3.BoolVal(value)
            else:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise SolverDAGError(f"{name} needs an integer value")
                if z3.is_bv(symbol):
                    if not 0 <= value < 2 ** symbol.size():
                        raise SolverDAGError(f"{name} is outside its raw BitVec width")
                    literal = z3.BitVecVal(value, symbol.size())
                else:
                    literal = z3.IntVal(value)
            pairs.append((symbol, literal))
        return pairs

    def classify(self, values: Mapping[str, Any]) -> frozenset[str]:
        """Replay the SAME predicates on concrete accepted inputs, not labels.

        Call only for a complete matched job after independent output checking.
        This returns inferred numerical bins, never internal signal observations.
        """
        if self.model_scope != "exact":
            raise SolverDAGError("A relaxed/subset model is not a runtime classifier")
        pairs = self._substitutions(values)
        if not all(_concrete(z3.substitute(c, *pairs)) for c in self.constraints):
            raise SolverDAGError("Input assignment violates the declared legal domain")
        return frozenset(name for name, predicate in self.bins.items()
                         if _concrete(z3.substitute(predicate, *pairs)))

    def solve(self, target: str, *, timeout_ms: int = 10_000) -> SolverTargetResult:
        """Check reachability and extract raw values; not yet replayed stimulus."""
        return self._solve(target, timeout_ms=timeout_ms, exclusions=[])

    def _solve(self, target: str, *, timeout_ms: int,
               exclusions: Sequence[z3.BoolRef]) -> SolverTargetResult:
        _positive_integer(timeout_ms, "timeout_ms")
        if target not in self.bins:
            raise SolverDAGError(f"Undeclared target bin: {target}")
        solver = z3.Solver()
        solver.set(timeout=timeout_ms)
        solver.add(*self.constraints, self.bins[target], *exclusions)
        status = solver.check()
        if status == z3.unsat:
            outcome = ("no_witness_in_subset" if self.model_scope == "search_subset"
                       else "unsat")
            return SolverTargetResult(outcome, target, self.model_scope,
                                      "UNSAT under the authored model; contract correspondence still needs review")
        if status != z3.sat:
            return SolverTargetResult("unknown", target, self.model_scope,
                                      solver.reason_unknown())
        model = solver.model()
        values = {name: _concrete(model.eval(symbol, model_completion=True))
                  for name, symbol in self.inputs.items()}
        return SolverTargetResult("sat", target, self.model_scope,
                                  "Candidate input values; concrete replay is still required", values)

    def generate(
        self, target: str, *, decode: Callable[[Mapping[str, Any]], Any],
        replay: Callable[[Any, str], bool], timeout_ms: int = 10_000,
        max_attempts: int = 1,
    ) -> SolverTargetResult:
        """Solve -> decode logical stimulus -> independently confirm legality/bin.

        replay must check legal DUT inputs AND the actual target predicate using
        the independent contract golden. It must not just return True or re-run
        this symbolic model. Failed abstract witnesses can be blocked and retried;
        exhausting them never establishes that the real bin is unreachable.
        """
        _positive_integer(max_attempts, "max_attempts")
        exclusions: list[z3.BoolRef] = []
        for attempt in range(1, max_attempts + 1):
            result = self._solve(target, timeout_ms=timeout_ms, exclusions=exclusions)
            if result.status != "sat":
                if exclusions and result.status != "unknown":
                    return SolverTargetResult("replay_failed", target, self.model_scope,
                                              "Candidate search exhausted after concrete replay rejection",
                                              attempts=attempt)
                return SolverTargetResult(result.status, target, self.model_scope,
                                          result.reason, attempts=attempt)
            stimulus = decode(dict(result.inputs))
            try:
                accepted = replay(stimulus, target)
            except TypeError as exc:
                if exc.__traceback__.tb_next is not None:
                    raise
                try:
                    replay_signature = signature(replay)
                except (TypeError, ValueError):
                    replay_signature = None
                if replay_signature is not None:
                    try:
                        replay_signature.bind(stimulus, target)
                    except TypeError:
                        raise SolverDAGError(
                            "OperationSolverDAG replay callback must accept (stimulus, target)"
                        ) from exc
                raise
            if not isinstance(accepted, bool):
                raise SolverDAGError("Independent replay must return a Boolean decision")
            if accepted:
                return SolverTargetResult("witness", target, self.model_scope,
                                          "Legal target stimulus confirmed by concrete replay; not a DUT hit",
                                          result.inputs, stimulus, attempt)
            exclusions.append(z3.Or(*(s != literal for s, literal in
                                      self._substitutions(result.inputs))))
        return SolverTargetResult("replay_failed", target, self.model_scope,
                                  "No candidate passed independent legality/target replay",
                                  attempts=max_attempts)


def record_solver_fallback(*, targets: Sequence[str], unsupported_semantics: str,
                           reason: str, alternative_validation: str) -> dict[str, Any]:
    """Describe a representation gap, not UNSAT/timeout or a coverage waiver.

    This is an authoring record, not validation of the LLM's justification.
    Keep it in a generated reference module's SOLVER_FALLBACKS list and summarize
    the gap in known_verification_gaps. It is not a coverage-function parameter.
    """
    if (not targets or isinstance(targets, str)
            or any(not isinstance(t, str) or not t.strip() for t in targets)):
        raise SolverDAGError("Fallback must identify the affected target bins")
    for value in (unsupported_semantics, reason, alternative_validation):
        if not isinstance(value, str) or not value.strip():
            raise SolverDAGError("Fallback needs unsupported semantics, reason and alternative validation")
    return {"targets": list(targets), "unsupported_semantics": unsupported_semantics,
            "reason": reason, "alternative_validation": alternative_validation,
            "status": "representation_gap_requires_review"}
