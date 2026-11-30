"""Signed dot product, exact products and wrap after each add; no scaling/packing.

The caller supplies/reset-starts a single frame DUT and a clock. Channels carry
raw bit patterns a,b and result. Rebind every arithmetic and transport assumption
to the frozen contract before adapting this example.
"""
from multigent.verifier_tool import capture_public_port_trace
from multigent.verifier_tool.extensions.retrieval.examples.stall import exchange
from multigent.verifier_tool.extensions.retrieval.examples.reduction import (
    build_solver, generate_case, golden_trace,
)


def signed(raw, width):
    assert type(raw) is int and 0 <= raw < (1 << width), 'Invalid raw word'
    return raw - (1 << width) if raw >= (1 << (width - 1)) else raw


def check_observed(model, target, planned, trace, source, sink, operand_bits, accumulator_bits):
    accepted = [row for row in trace if row[source['valid']] and row[source['ready']]]
    retired = [row for row in trace if row[sink['valid']] and row[sink['ready']]]
    assert len(accepted) == len(planned['A']) and len(retired) == 1, 'Missing/extra transfers'
    case = {'A': [signed(row[source['fields']['a']], operand_bits) for row in accepted],
            'B': [signed(row[source['fields']['b']], operand_bits) for row in accepted]}
    assert case == planned, 'DUT accepted different input values/order'
    expected, bins, stages = golden_trace(case, operand_bits, accumulator_bits)
    actual = signed(retired[0][sink['fields']['result']], accumulator_bits)
    assert actual == expected, 'DUT output differs from independent golden'
    assignments = {**{f'a_{i}': value for i, value in enumerate(case['A'])},
                   **{f'b_{i}': value for i, value in enumerate(case['B'])}}
    assert model.classify(assignments) == bins, 'Solver/golden predicate mismatch'
    assert target in bins, 'Accepted inputs did not meet the requested target'
    # This is input/golden-derived coverage, not an internal RTL observation.
    return {'accepted': case, 'expected': expected, 'actual': actual,
            'golden_trace': stages, 'coverage': sorted(bins)}


async def run(dut, clock, source, sink, *, target='positive_overflow', count=2,
              operand_bits=8, accumulator_bits=8):
    model = build_solver(count, operand_bits, accumulator_bits)
    solved = generate_case(model, target, count, operand_bits, accumulator_bits)
    assert solved.status == 'witness', f'No independently replayed witness: {solved.status}'
    case = solved.stimulus  # Concrete integers, never symbolic Z3 objects.
    mask = (1 << operand_bits) - 1
    beats = [{'a': a & mask, 'b': b & mask} for a, b in zip(case['A'], case['B'])]
    names = tuple(dict.fromkeys([source['valid'], source['ready'], sink['valid'],
        sink['ready'], *source['fields'].values(), *sink['fields'].values()]))
    evidence = await capture_public_port_trace(dut, clock, names,
        exchange(dut, clock, source, sink, beats), timeout_cycles=256, tail_cycles=3)
    return {'solve_status': solved.status, 'evidence': evidence,
            **check_observed(model, target, case, evidence['cycle_trace'], source, sink,
                             operand_bits, accumulator_bits)}
