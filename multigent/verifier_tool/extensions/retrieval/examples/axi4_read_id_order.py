"""Use an AXI4 responder and verify each ID's accepted reads in issue order."""

from collections import defaultdict, deque

from multigent.verifier_tool.protocol.stimulus.drivers.axi4_outstanding import (
    serve_axi4_protocol_transactions,
)


def check_read_responses(bursts, responses):
    """Check accepted R beats against caller-supplied (ID, address, words) bursts."""
    pending = defaultdict(deque)
    for rid, _, words in bursts:
        pending[rid].extend(
            (word, 0, int(index == len(words) - 1)) for index, word in enumerate(words)
        )
    for response in responses:
        rid = response["id"]
        if not pending.get(rid):
            raise AssertionError(f"Unexpected AXI4 read response for RID {rid}")
        expected = pending[rid].popleft()
        observed = (response["data"], response["resp"], response["last"])
        if observed != expected:
            raise AssertionError(f"AXI4 read beat mismatch for RID {rid}: {observed} != {expected}")
    missing = {rid: len(beats) for rid, beats in pending.items() if beats}
    if missing:
        raise AssertionError(f"Missing AXI4 read beats by RID: {missing}")


async def run(dut, clock_name, group, issue_reads, bursts, *, seed=6, timeout_cycles=128):
    """Serve aligned 32-bit INCR reads with disjoint addresses and distinct words.

    issue_reads is a bounded coroutine function that drives the manager through
    its public interface, issues all planned requests, and permits R handshakes.
    Supply expected bursts independently of captured traffic. Use distinct words
    to expose a wrong RID or reordered beats within one ID.
    """
    from cocotb import start_soon

    bursts = tuple((rid, address, tuple(words)) for rid, address, words in bursts)
    planned = [
        (rid, address, len(words) - 1, 2, 1) for rid, address, words in bursts
    ]
    memory_words = {
        address + 4 * index: word
        for _, address, words in bursts for index, word in enumerate(words)
    }
    server = start_soon(serve_axi4_protocol_transactions(
        dut, clock_name, group, {"read": len(bursts), "write": 0},
        read_data=lambda request, _: memory_words[request["beat_address"]],
        seed=seed, max_extra_cycles=12, timeout_cycles=timeout_cycles,
    ))
    try:
        await issue_reads()
        evidence = await server
    finally:
        server.cancel()

    accepted = [
        tuple(request[key] for key in ("id", "addr", "len", "size", "burst"))
        for request in evidence["read_requests"]
    ]
    if accepted != planned:
        raise AssertionError(f"Accepted AXI4 reads differ from planned reads: {accepted} != {planned}")
    check_read_responses(bursts, evidence["read_responses"])
    return evidence
