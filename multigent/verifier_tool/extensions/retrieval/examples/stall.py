"""One-clock ready/valid output stability; caller binds actual contract channels."""
import cocotb
from multigent.verifier_tool import (
    capture_public_port_trace, collect_protocol_transfers, drive_protocol_transfers,
)
from multigent.verifier_tool.protocol.assertion.assertion_checkers import check_stall_stability


async def exchange(dut, clock, source, sink, beats, *, output_count=1, stall_cycles=3):
    # Clock/reset are caller-owned. Collect concurrently to avoid deadlocking a
    # producer which cannot finish until its output is consumed.
    receiver = cocotb.start_soon(collect_protocol_transfers(
        dut, clock, sink, count=output_count,
        initial_valid_stall_cycles=stall_cycles, timeout_cycles=128))
    try:
        await drive_protocol_transfers(dut, clock, source, beats, timeout_cycles=128)
        return await receiver
    finally:
        if not receiver.done():
            receiver.cancel()


def classify_stalls(trace, sink):
    # Falling-edge + settle + ReadOnly samples describe the next accepting edge.
    plan = {'stalls': [{'id': 'output_stall', 'valid': sink['valid'],
        'ready': sink['ready'], 'content': list(sink['fields'].values())}]}
    state, lengths = {}, []
    for snapshot in trace:
        lengths.extend(check_stall_stability(snapshot, plan, state).values())
    # An unfinished stall is not a completed length bin.
    assert not state.get('stalls'), 'Trace ended with a stalled presentation'
    hits = {f'stall_{length}' for length in lengths}
    return {'completed_lengths': lengths, 'coverage': sorted(hits)}


async def run(dut, clock, source, sink, beats, *, stall_cycles=3):
    names = tuple(dict.fromkeys([source['valid'], source['ready'], sink['valid'],
        sink['ready'], *source['fields'].values(), *sink['fields'].values()]))
    evidence = await capture_public_port_trace(dut, clock, names,
        exchange(dut, clock, source, sink, beats, stall_cycles=stall_cycles),
        timeout_cycles=256, tail_cycles=3)
    report = classify_stalls(evidence['cycle_trace'], sink)
    # Scenario request alone never earns credit; lengths come from snapshots.
    return {'evidence': evidence, **report}
