"""Example semantics: synchronous active-high reset, one accepted frame, pulse done.

Completion follows one output retirement. Abort, CDC and sticky status require
different contract-specific checkers; this example does not implement them.
"""
from cocotb.triggers import ClockCycles, FallingEdge
from multigent.verifier_tool import capture_public_port_trace, partition_reset_epochs
from multigent.verifier_tool.extensions.retrieval.examples.stall import exchange


def check_epoch(trace, reset, source, sink, done, *, input_count):
    partition = partition_reset_epochs(trace, reset_signal=reset, reset_active_value=1)
    assert not partition['incomplete_reset_trace'], 'Unreleased reset at trace end'
    assert len(partition['epochs']) == 1, 'This example checks exactly one reset/job epoch'
    assert all(not row[done] for row in partition['unscoped_prefix']), 'Unscoped completion'
    hits = set()
    for epoch in partition['epochs']:
        rows = epoch['active_cycle_trace']
        accepted = [i for i, row in enumerate(rows) if row[source['valid']] and row[source['ready']]]
        retired = [i for i, row in enumerate(rows) if row[sink['valid']] and row[sink['ready']]]
        completed = [i for i, row in enumerate(rows) if row[done]]
        assert len(accepted) == input_count and len(retired) == 1, 'Incomplete/extra job traffic'
        assert len(completed) == 1, 'Missing/extra completion or incorrect pulse width'
        assert accepted[-1] < retired[0] < completed[0], 'Wrong job/completion ordering'
        hits.update({'reset_release', 'job_accepted', 'completion_after_retirement'})
    return {'coverage': sorted(hits), 'epochs': partition}


async def run(dut, clock, reset, source, sink, done, beats):
    async def scenario():
        await FallingEdge(getattr(dut, clock))
        getattr(dut, reset).value = 1
        await ClockCycles(getattr(dut, clock), 2)
        await FallingEdge(getattr(dut, clock))
        getattr(dut, reset).value = 0
        return await exchange(dut, clock, source, sink, beats, stall_cycles=0)
    names = tuple(dict.fromkeys([reset, done, source['valid'], source['ready'],
        sink['valid'], sink['ready'], *source['fields'].values(), *sink['fields'].values()]))
    evidence = await capture_public_port_trace(dut, clock, names, scenario(),
        timeout_cycles=256, tail_cycles=4)
    return {'evidence': evidence, **check_epoch(evidence['cycle_trace'], reset,
        source, sink, done, input_count=len(beats))}
