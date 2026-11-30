"""Executable, design-independent RAG examples for explicit Z3 authoring.

Not qualified oracles, frozen requirements, or benchmark candidate artifacts.
The examples show modelling AND stimulus extraction, not just a SAT label.
"""
from __future__ import annotations

from typing import Any, Mapping

import yaml


REDUCTION_EXAMPLE = '''import z3
from multigent.verifier_tool import OperationSolverDAG


def build_solver(count, operand_bits, accumulator_bits):
    # Example semantics ONLY: signed dot product, exact product, wrap each add.
    # Replace with the frozen contract's actual stages/conversions and all bins.
    lo, hi = -(1 << (operand_bits - 1)), (1 << (operand_bits - 1)) - 1
    acc_lo, acc_hi = -(1 << (accumulator_bits - 1)), (1 << (accumulator_bits - 1)) - 1
    modulus = 1 << accumulator_bits
    a = [z3.Int(f"a_{i}") for i in range(count)]
    b = [z3.Int(f"b_{i}") for i in range(count)]
    inputs = {**{f"a_{i}": v for i, v in enumerate(a)},
              **{f"b_{i}": v for i, v in enumerate(b)}}
    constraints = [z3.And(v >= lo, v <= hi) for v in inputs.values()]
    stages, mathematical_prefixes = {}, []
    converted = z3.IntVal(0)
    for i in range(count):
        product = a[i] * b[i]
        mathematical = converted + product
        converted = (mathematical - acc_lo) % modulus + acc_lo
        stages[f"product_{i}"] = product
        stages[f"mathematical_prefix_{i}"] = mathematical
        stages[f"converted_accumulator_{i}"] = converted
        mathematical_prefixes.append(mathematical)
    return OperationSolverDAG(
        inputs=inputs, stages=stages, constraints=constraints,
        bins={"positive_overflow": z3.Or(*[v > acc_hi for v in mathematical_prefixes]),
              "negative_overflow": z3.Or(*[v < acc_lo for v in mathematical_prefixes]),
              "no_overflow": z3.And(*[z3.And(v >= acc_lo, v <= acc_hi)
                                      for v in mathematical_prefixes])},
        semantics="Signed operands; exact products; two's-complement wrap after each add; full legal input domain",
    )


def independent_golden(case, operand_bits, accumulator_bits):
    # Ordinary Python reference, independent of the Z3 expressions.
    lo, hi = -(1 << (operand_bits - 1)), (1 << (operand_bits - 1)) - 1
    low, high = -(1 << (accumulator_bits - 1)), (1 << (accumulator_bits - 1)) - 1
    if not case["A"] or len(case["A"]) != len(case["B"]):
        raise ValueError("Incomplete logical operands")
    if any(type(v) is not int or not lo <= v <= hi for v in case["A"] + case["B"]):
        raise ValueError("Illegal operand")
    accumulator, prefixes = 0, []
    for a, b in zip(case["A"], case["B"]):
        mathematical = accumulator + a * b
        prefixes.append(mathematical)
        accumulator = (mathematical - low) % (1 << accumulator_bits) + low
    bins = set()
    if any(v > high for v in prefixes):
        bins.add("positive_overflow")
    if any(v < low for v in prefixes):
        bins.add("negative_overflow")
    if all(low <= v <= high for v in prefixes):
        bins.add("no_overflow")
    return accumulator, bins


def generate_case(model, target, count, operand_bits, accumulator_bits):
    def decode(values):
        return {"A": [values[f"a_{i}"] for i in range(count)],
                "B": [values[f"b_{i}"] for i in range(count)]}

    def replay(case, requested_bin):
        _, actual_bins = independent_golden(case, operand_bits, accumulator_bits)
        return len(case["A"]) == count and requested_bin in actual_bins

    # result.stimulus holds real logical input values only when status == witness.
    # Pass those values to the actual adapter/driver, not solver objects.
    return model.generate(target, decode=decode, replay=replay, max_attempts=3)


def checked_coverage(model, accepted_case, observed_output, operand_bits, accumulator_bits):
    expected, _ = independent_golden(accepted_case, operand_bits, accumulator_bits)
    assert observed_output == expected
    values = {**{f"a_{i}": v for i, v in enumerate(accepted_case["A"])},
              **{f"b_{i}": v for i, v in enumerate(accepted_case["B"])}}
    # Same named bin expressions as the solver, using ACTUALLY accepted inputs.
    # The caller still owns job association, output cardinality and recording.
    return model.classify(values)
'''


PIECEWISE_EXAMPLE = '''import z3
from multigent.verifier_tool import OperationSolverDAG


def build_solver(input_bits, divisor, low, high):
    # Example ONLY: positive integer divisor, floor division, then clipping.
    # For truncate-toward-zero or another rule write that rule explicitly.
    if divisor <= 0 or low >= high:
        raise ValueError("Invalid example parameters")
    value = z3.Int("operand")
    scaled = value / divisor  # Int / positive Int has floor semantics in Z3.
    clipped = z3.If(scaled < low, low, z3.If(scaled > high, high, scaled))
    return OperationSolverDAG(
        inputs={"value": value}, stages={"scaled": scaled, "clipped": clipped},
        constraints=[value >= -(1 << (input_bits - 1)),
                     value <= (1 << (input_bits - 1)) - 1],
        bins={"below_range": scaled < low, "above_range": scaled > high,
              "at_low_boundary": scaled == low},
        semantics="Signed raw integer input; floor divide by positive constant; clip to declared bounds",
    )


def generate_case(model, target, input_bits, divisor, low, high):
    def replay(case, requested_bin):
        value = case["value"]
        if type(value) is not int or not -(1 << (input_bits - 1)) <= value < (1 << (input_bits - 1)):
            return False
        scaled = value // divisor  # Independent concrete math and target check.
        predicates = {"below_range": scaled < low, "above_range": scaled > high,
                      "at_low_boundary": scaled == low}
        return predicates[requested_bin]

    return model.generate(target, decode=lambda v: {"value": v["value"]}, replay=replay)
'''


def retrieve_operation_solver_examples(request: Mapping[str, Any]) -> list[dict[str, str]]:
    """Select an authoring shape separately from qualified feature analogues."""
    if request.get("domain") != "operation":
        return []
    text = str([request.get("feature_name", ""), request.get("semantics", {})]).lower()
    piecewise = any(term in text for term in ("clip", "saturat", "quantiz", "round", "piecewise"))
    if not piecewise and not any(term in text for term in ('reduction', 'dot', 'matmul', 'fir', 'convol', 'accumulat', 'weighted sum')):
        return []
    return [{
        "id": "solver.explicit_piecewise" if piecewise else "solver.explicit_reduction",
        "source": "extensions/retrieval/solver_examples.py",
        "usage": "authoring_example_only_not_a_contract_or_qualified_oracle",
        "adaptation_requirements": (
            "Author the actual frozen operation DAG and each exact bin predicate. "
            "Example bin names and arithmetic add no requirements. Complete legal "
            "constraints, decoding and independent golden replay are required. "
            "No matching numeric family is implied by this generic shape. "
            "Import OperationSolverDAG and record_solver_fallback from the public "
            "multigent.verifier_tool facade when used. Wire generate_case into "
            "the executed stimulus, drive its decoded witness through the actual "
            "adapter/driver, and retain solve/replay outcomes. A disconnected "
            "builder, import or self-report is not a Z3 implementation in use. "
            "Input-output observability limits do not by themselves prevent "
            "solver generation of legal inputs or representable arithmetic bins. "
            "In this helper's exact ABI, stages are connected expressions of the "
            "declared inputs, not fresh intermediate Int symbols. Auxiliary symbols "
            "require an explicitly justified non-exact scope and independent replay."
        ),
        "python": PIECEWISE_EXAMPLE if piecewise else REDUCTION_EXAMPLE,
    }]


def render_solver_authoring_examples(architecture: Mapping[str, Any]) -> str:
    """Cover novel baseline operations too, not only extension requests."""
    examples = {}
    subjects = [
        {"domain": "operation", "feature_name": op.get("kind", ""),
         "semantics": op.get("semantics", "")}
        for op in architecture.get("operations", []) if isinstance(op, Mapping)
    ] + [r for r in architecture.get("verification_extensions", []) if isinstance(r, Mapping)]
    for subject in subjects:
        for example in retrieve_operation_solver_examples(subject):
            examples.setdefault(example["id"], example)
    if not examples:
        return ""
    return "SOLVER AUTHORING EXAMPLES (ADAPT, DO NOT SUBSTITUTE SEMANTICS)\n" + yaml.safe_dump(
        list(examples.values()), sort_keys=False, default_flow_style=False
    ).rstrip()
