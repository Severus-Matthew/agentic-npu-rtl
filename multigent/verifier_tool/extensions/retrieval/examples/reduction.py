import z3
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


def golden_trace(case, operand_bits, accumulator_bits):
    expected, bins = independent_golden(case, operand_bits, accumulator_bits)
    low = -(1 << (accumulator_bits - 1))
    acc, trace = 0, []
    for a, b in zip(case["A"], case["B"]):
        mathematical = acc + a * b
        acc = (mathematical - low) % (1 << accumulator_bits) + low
        trace.append({"mathematical_prefix": mathematical, "converted": acc})
    return expected, bins, trace
