"""Full-AXI4 multi-outstanding, ID-correlated, out-of-order-completing drive.

This is the driver -- the thin, wire-protocol-specific layer of the
memory/adapter/driver split documented in
`../../../pool/operation_metadata/README.md`'s custom_mmio section.
`../adapter/` (operation-contract-aware: address windows, canonical value
packing) and `../memory/` (raw byte storage) are the two reusable layers
underneath; nothing address- or object-related is re-derived here.

Built on `cocotbext-axi`'s low-level channel sink/source primitives
(`cocotbext.axi.axi_channels`) directly -- not its `AxiSlave`/`AxiRam`
convenience wrappers -- because those wrappers' own `_process_read`/
`_process_write` loops service one accepted request fully (through its
response) before starting the next: strictly in issue order despite
carrying an ID, which is legal AXI4 behavior but defeats the purpose of
this module, which exists specifically to drive genuinely out-of-order
completions so `operation_metadata/protocol.py`'s capture engine (and,
transitively, any real DUT) is exercised against the corner case the AXI4
spec permits but does not require. This also lets every data object share
one `OperationMemoryAdapter` at independently chosen base addresses, which
`AxiRam`'s own private, single-purpose memory does not support.

Scope: same-ID requests complete in issue order (per AMBA AXI4); different
IDs complete in a seeded-random relative order via `RandomCompletionScheduler`,
reproducible from a fixed seed. `FIXED`, `INCR`, and legal-length `WRAP` bursts
are mapped through the same exact transfer windows used by the AXI checkers.
Aligned byte/halfword transfers and legal unaligned INCR starts use actual
address-selected bus lanes and WSTRB bytes. An `id` field must be bound on the address channels (the scheduler's
key) *and* on the response/read-data channels (so the capture engine this
proves out against can actually see it on the wire) -- a full-AXI4 design
without physical IDs needs a different single-outstanding AXI4 driver; it is
not AXI4-Lite.
"""
from __future__ import annotations

from itertools import cycle
from typing import Any, Mapping, MutableMapping, Sequence

from ..._shared.axi_addressing import axi_lane_mask, axi_transfer_windows
from ..._shared.operation_memory_adapter import OperationMemoryAdapter, word_count, adapter_word_count
from ..._shared.bus_binding import bind_channel_bus
from ..._shared.completion_scheduler import RandomCompletionScheduler

AXI4_OUTSTANDING_ID_CHANNELS = ("write_address", "write_response", "read_address", "read_data")


class Axi4OutstandingDriveError(AssertionError):
    """A full-AXI4 scenario cannot be driven with this adapter."""


_bind_channel_bus = bind_channel_bus


def _require_channels(
    group: Mapping[str, Any], *, needs_read: bool = True, needs_write: bool = True,
) -> dict[str, Mapping[str, Any]]:
    """`needs_read`/`needs_write` narrow this to a single-capability group --
    e.g. one of three independent read-only/write-only manager ports (real
    Vitis HLS `gmem_a`/`gmem_b`/`gmem_c`-style kernels) rather than one shared
    group carrying both directions. Both default True for the original,
    single-shared-group callers."""

    if group.get("profile") != "axi4" or group.get("endpoint_role") != "manager":
        raise Axi4OutstandingDriveError("memory operation requires one DUT-manager AXI4 group")
    channels = group.get("channels", {})
    required = set()
    if needs_write:
        required |= {"write_address", "write_data", "write_response"}
    if needs_read:
        required |= {"read_address", "read_data"}
    if not required <= set(channels):
        raise Axi4OutstandingDriveError(
            f"AXI4 group is missing channels {sorted(required - set(channels))}"
        )
    for kind in AXI4_OUTSTANDING_ID_CHANNELS:
        if kind not in required:
            continue
        if "id" not in channels[kind].get("fields", {}):
            raise Axi4OutstandingDriveError(
                f"this adapter requires an id field bound on {kind!r} -- both to key the "
                "completion scheduler and so the capture engine can see it on the wire "
                "(a no-ID full-AXI4 design needs a different driver, not AXI4-Lite)"
            )
    return dict(channels)


def _burst_addresses(addr: int, length: int, num_bytes: int, burst: int) -> list[int]:
    try:
        if num_bytes <= 0 or num_bytes & (num_bytes - 1):
            raise ValueError("AXI4 transfer width must be a positive power of two")
        return [
            lower for lower, _upper in axi_transfer_windows(
                {"addr": addr, "len": length - 1, "size": num_bytes.bit_length() - 1,
                 "burst": burst}
            )
        ]
    except ValueError as exc:
        raise Axi4OutstandingDriveError(str(exc)) from exc


def _response_code(option: str, policy: Any, request: Mapping[str, int]) -> int:
    value = policy(request) if callable(policy) else policy
    try:
        return int(value)
    except TypeError as exc:
        if not isinstance(value, Mapping):
            raise
        raise Axi4OutstandingDriveError(
            f"AXI4 responder {option} expects a scalar response code; received a mapping"
        ) from exc


def _read_data_word(policy: Any, request: Mapping[str, int], beat_index: int) -> int:
    value = policy(request, beat_index) if callable(policy) else policy
    try:
        return int(value)
    except TypeError as exc:
        if not isinstance(value, (Mapping, Sequence)):
            raise
        raise Axi4OutstandingDriveError(
            "AXI4 responder read_data expects one scalar word per beat; received a collection"
        ) from exc


async def serve_axi4_protocol_transactions(
    dut: Any,
    clock_name: str,
    group: Mapping[str, Any],
    request_counts: Mapping[str, int],
    *,
    read_data: int | Any = 0,
    read_response: int | Any = 0,
    write_response: int | Any = 0,
    request_pause_patterns: Mapping[str, Sequence[bool]] | None = None,
    seed: int | None = 0,
    max_extra_cycles: int = 0,
    timeout_cycles: int = 4096,
) -> dict[str, Any]:
    """Serve a bounded full-AXI4 protocol scenario without operation metadata.

    This is the protocol-only counterpart of :func:`execute_axi4_memory_job`.
    It reuses the same compiled group binding and same-ID completion scheduler,
    but deliberately knows nothing about tensors, object address windows, or a
    golden operation.  A bridge extension can therefore drive its custom-side
    request with another reusable driver and use this responder for the AXI
    participant.

    ``request_counts`` has exact ``read`` and ``write`` keys and makes bounded
    termination part of the component ABI rather than a hidden optional
    requirement. ``read_data`` may be an integer or
    ``callable(request, beat_index)``.
    ``read_response`` and ``write_response`` may be integers or
    ``callable(request)`` returning a scalar response code. Each request mapping
    contains the accepted wire address, ID, burst fields, and a one-based
    sequence number. The function
    returns only handshake-derived evidence and stops after the explicitly
    bounded request counts have completed on the real response channels.

    ``request_pause_patterns`` optionally maps ``read_address``,
    ``write_address``, and/or ``write_data`` to a nonempty repeating boolean
    schedule.  True pauses the responder's READY for that cycle.  This is the
    protocol-independent way for a test to exercise manager-side request
    backpressure and independent AXI write-channel ordering without directly
    fighting the cocotbext-axi channel drivers for signal ownership.
    """

    import cocotb
    from cocotb.triggers import RisingEdge
    from cocotbext.axi.axi_channels import (
        AxiARSink,
        AxiAWSink,
        AxiBSource,
        AxiRSource,
        AxiWSink,
    )

    unknown_count_keys = set(request_counts) - {"read", "write"}
    if unknown_count_keys:
        raise Axi4OutstandingDriveError(
            f"unknown AXI4 request count keys {sorted(unknown_count_keys)}"
        )
    expected_read_requests = int(request_counts.get("read", 0))
    expected_write_requests = int(request_counts.get("write", 0))
    if expected_read_requests < 0 or expected_write_requests < 0:
        raise Axi4OutstandingDriveError("expected AXI4 request counts must be nonnegative")
    if not expected_read_requests and not expected_write_requests:
        raise Axi4OutstandingDriveError(
            "protocol-only AXI4 responder requires at least one bounded request"
        )
    if timeout_cycles <= 0:
        raise Axi4OutstandingDriveError("AXI4 responder timeout must be positive")

    needs_read = expected_read_requests > 0
    needs_write = expected_write_requests > 0
    channels = _require_channels(
        group, needs_read=needs_read, needs_write=needs_write
    )
    clock = getattr(dut, clock_name)

    def driver_bus(kind: str) -> Any:
        channel = channels[kind]
        lock_metadata = channel.get("field_metadata", {}).get("lock", {})
        omit = (
            ("lock",)
            if isinstance(lock_metadata, Mapping)
            and lock_metadata.get("physical_encoding") == "legacy_hls_2bit"
            and "lock" in channel.get("fields", {})
            else ()
        )
        return _bind_channel_bus(dut, channel, omit_fields=omit)

    aw_channel = AxiAWSink(driver_bus("write_address"), clock) if needs_write else None
    w_channel = (
        AxiWSink(_bind_channel_bus(dut, channels["write_data"]), clock)
        if needs_write
        else None
    )
    b_bus = _bind_channel_bus(dut, channels["write_response"]) if needs_write else None
    b_channel = AxiBSource(b_bus, clock) if needs_write else None
    ar_channel = AxiARSink(driver_bus("read_address"), clock) if needs_read else None
    r_bus = _bind_channel_bus(dut, channels["read_data"]) if needs_read else None
    r_channel = AxiRSource(r_bus, clock) if needs_read else None

    pause_patterns = dict(request_pause_patterns or {})
    pause_channels = {
        "read_address": ar_channel,
        "write_address": aw_channel,
        "write_data": w_channel,
    }
    unknown_pause_channels = set(pause_patterns) - set(pause_channels)
    if unknown_pause_channels:
        raise Axi4OutstandingDriveError(
            "unknown AXI4 request pause channel(s) "
            + repr(sorted(unknown_pause_channels))
        )
    for kind, raw_pattern in pause_patterns.items():
        channel = pause_channels[kind]
        if channel is None:
            raise Axi4OutstandingDriveError(
                f"pause pattern targets inactive AXI4 channel {kind!r}"
            )
        if isinstance(raw_pattern, (str, bytes)) or not isinstance(
            raw_pattern, Sequence
        ):
            raise Axi4OutstandingDriveError(
                f"pause pattern for {kind!r} must be a sequence"
            )
        pattern = tuple(bool(item) for item in raw_pattern)
        if not pattern:
            raise Axi4OutstandingDriveError(
                f"pause pattern for {kind!r} must not be empty"
            )
        channel.set_pause_generator(cycle(pattern))

    evidence: dict[str, Any] = {
        "read_requests": [],
        "read_responses": [],
        "write_requests": [],
        "write_data": [],
        "write_responses": [],
    }
    progress = {
        "read_requests": 0,
        "read_requests_prepared": 0,
        "read_beats_expected": 0,
        "read_beats_completed": 0,
        "write_requests": 0,
        "write_beats_completed": 0,
        "write_responses_completed": 0,
    }
    read_scheduler = RandomCompletionScheduler(
        clock, seed=seed, max_extra_cycles=max_extra_cycles
    )
    write_scheduler = RandomCompletionScheduler(
        clock, seed=seed, max_extra_cycles=max_extra_cycles
    )
    child_tasks: list[Any] = []

    async def serve_read(raw: Any, sequence: int) -> None:
        request = {
            "sequence": sequence,
            "id": int(getattr(raw, "arid", 0)),
            "addr": int(raw.araddr),
            "len": int(getattr(raw, "arlen", 0)),
            "size": int(getattr(raw, "arsize", 2)),
            "burst": int(getattr(raw, "arburst", 1)),
        }
        windows = axi_transfer_windows(
            {
                "addr": request["addr"],
                "len": request["len"],
                "size": request["size"],
                "burst": request["burst"],
            }
        )
        request["beats"] = len(windows)
        evidence["read_requests"].append(dict(request))
        progress["read_beats_expected"] += len(windows)
        progress["read_requests_prepared"] += 1
        resp = _response_code("read_response", read_response, request)

        async def send() -> None:
            for beat_index, (lower, _upper) in enumerate(windows):
                context = {**request, "beat_address": int(lower)}
                data = _read_data_word(read_data, context, beat_index)
                beat = r_channel._transaction_obj()
                beat.rid = request["id"]
                beat.rdata = data
                beat.rresp = resp
                beat.rlast = int(beat_index == len(windows) - 1)
                await r_channel.send(beat)

        await read_scheduler.schedule(request["id"], send)

    async def accept_reads() -> None:
        while progress["read_requests"] < expected_read_requests:
            raw = await ar_channel.recv()
            progress["read_requests"] += 1
            child_tasks.append(
                cocotb.start_soon(serve_read(raw, progress["read_requests"]))
            )

    async def serve_write(raw: Any, sequence: int) -> None:
        request = {
            "sequence": sequence,
            "id": int(getattr(raw, "awid", 0)),
            "addr": int(raw.awaddr),
            "len": int(getattr(raw, "awlen", 0)),
            "size": int(getattr(raw, "awsize", 2)),
            "burst": int(getattr(raw, "awburst", 1)),
        }
        windows = axi_transfer_windows(
            {
                "addr": request["addr"],
                "len": request["len"],
                "size": request["size"],
                "burst": request["burst"],
            }
        )
        request["beats"] = len(windows)
        evidence["write_requests"].append(dict(request))
        for beat_index, (lower, _upper) in enumerate(windows):
            raw_data = await w_channel.recv()
            data = int(raw_data.wdata)
            strb = int(getattr(raw_data, "wstrb", 0))
            evidence["write_data"].append(
                {
                    **request,
                    "beat_index": beat_index,
                    "beat_address": int(lower),
                    "data": data,
                    "strb": strb,
                    "last": int(getattr(raw_data, "wlast", beat_index == len(windows) - 1)),
                }
            )
            progress["write_beats_completed"] += 1
        resp = _response_code("write_response", write_response, request)

        async def send() -> None:
            beat = b_channel._transaction_obj()
            beat.bid = request["id"]
            beat.bresp = resp
            await b_channel.send(beat)

        await write_scheduler.schedule(request["id"], send)

    async def accept_writes() -> None:
        while progress["write_requests"] < expected_write_requests:
            raw = await aw_channel.recv()
            progress["write_requests"] += 1
            child_tasks.append(
                cocotb.start_soon(serve_write(raw, progress["write_requests"]))
            )

    async def count_read_responses() -> None:
        while True:
            await RisingEdge(clock)
            if int(r_bus.rvalid.value) and int(r_bus.rready.value):
                progress["read_beats_completed"] += 1
                evidence["read_responses"].append(
                    {
                        "id": int(getattr(r_bus, "rid").value),
                        "data": int(r_bus.rdata.value),
                        "resp": int(r_bus.rresp.value),
                        "last": int(r_bus.rlast.value),
                    }
                )

    async def count_write_responses() -> None:
        while True:
            await RisingEdge(clock)
            if int(b_bus.bvalid.value) and int(b_bus.bready.value):
                progress["write_responses_completed"] += 1
                evidence["write_responses"].append(
                    {
                        "id": int(getattr(b_bus, "bid").value),
                        "resp": int(b_bus.bresp.value),
                    }
                )

    tasks = [
        cocotb.start_soon(accept_reads()) if needs_read else None,
        cocotb.start_soon(accept_writes()) if needs_write else None,
        cocotb.start_soon(count_read_responses()) if needs_read else None,
        cocotb.start_soon(count_write_responses()) if needs_write else None,
    ]
    try:
        for _ in range(timeout_cycles):
            await RisingEdge(clock)
            reads_done = (
                progress["read_requests"] == expected_read_requests
                and progress["read_requests_prepared"] == expected_read_requests
                and progress["read_beats_completed"] == progress["read_beats_expected"]
            )
            writes_done = (
                progress["write_requests"] == expected_write_requests
                and progress["write_responses_completed"] == expected_write_requests
            )
            if reads_done and writes_done:
                return {**evidence, "progress": dict(progress)}
        raise Axi4OutstandingDriveError(
            "AXI4 protocol responder timed out: " + repr(progress)
        )
    finally:
        for task in (*tasks, *child_tasks):
            if task is not None:
                task.cancel()
        for channel in (aw_channel, w_channel, b_channel, ar_channel, r_channel):
            if channel is None:
                continue
            channel.clear_pause_generator()
            if channel._run_cr is not None:
                channel._run_cr.cancel()
                channel._run_cr = None
        if r_bus is not None:
            r_bus.rvalid.value = 0
        if b_bus is not None:
            b_bus.bvalid.value = 0




async def execute_axi4_memory_job(
    dut: Any,
    clock_name: str,
    group: Mapping[str, Any],
    operation: Mapping[str, Any],
    case: Mapping[str, Any],
    bases: Mapping[str, int],
    *,
    seed: int | None = None,
    max_extra_cycles: int = 4,
    read_error_at: int | None = None,
    write_error_at: int | None = None,
    abort_signal_name: str | None = None,
    reset_signal_name: str | None = None,
    reset_active_value: int = 0,
    stop_after: tuple[str, int] | None = None,
    first_transfer_simultaneous: bool = False,
    initial_sink_stall_cycles: int = 0,
    initial_sink_stall_cycles_by_kind: Mapping[str, int] | None = None,
    write_address_one_cycle_probe: bool = False,
    progress_state: MutableMapping[str, int] | None = None,
    timeout_cycles: int = 262_144,
    adapter: Any = None,
) -> list[dict[str, int]]:
    """Serve one exact memory job over full AXI4, completing out of order.

    Unlike `axi_lite.py::execute_axi_lite_memory_job`, base addresses are a
    required parameter here rather than computed internally, so a campaign
    can hold them fixed across a whole multi-outstanding scenario while
    varying which requests it issues concurrently. Returns each output
    object's accepted values in correct logical (address) order, read back
    from the shared memory image after every expected write word has been
    accepted -- never from wire arrival order, which a genuinely concurrent
    DUT need not preserve.
    """

    from cocotb.triggers import Edge, FallingEdge, RisingEdge, Timer
    import cocotb
    from cocotbext.axi.axi_channels import AxiAWSink, AxiWSink, AxiBSource, AxiARSink, AxiRSource

    # A binding's own operation may only ever have inputs (a read-only manager
    # port, e.g. a real Vitis HLS `gmem_a`) or only outputs (write-only,
    # `gmem_c`) rather than both directions on one shared group -- narrow
    # which channels this call actually requires/drives accordingly.
    needs_read = bool(operation.get("inputs"))
    needs_write = bool(operation.get("outputs"))
    channels = _require_channels(group, needs_read=needs_read, needs_write=needs_write)
    clock = getattr(dut, clock_name)

    def _driver_bus(kind: str) -> Any:
        channel = channels[kind]
        lock_metadata = channel.get("field_metadata", {}).get("lock", {})
        legacy_lock = (
            isinstance(lock_metadata, Mapping)
            and lock_metadata.get("physical_encoding") == "legacy_hls_2bit"
        )
        omit = ("lock",) if legacy_lock and "lock" in channel.get("fields", {}) else ()
        return _bind_channel_bus(dut, channel, omit_fields=omit)

    # cocotbext-axi hard-codes AXI4 AxLOCK as one bit.  A Vitis HLS legacy
    # two-bit physical port is still observed by the generated monitor and
    # normalized by our checker, but is intentionally omitted from the memory
    # model's optional bus view; serving memory never depends on AxLOCK.
    aw_channel = AxiAWSink(_driver_bus("write_address"), clock) if needs_write else None
    w_channel = AxiWSink(_bind_channel_bus(dut, channels["write_data"]), clock) if needs_write else None
    b_bus = _bind_channel_bus(dut, channels["write_response"]) if needs_write else None
    b_channel = AxiBSource(b_bus, clock) if needs_write else None
    ar_channel = AxiARSink(_driver_bus("read_address"), clock) if needs_read else None
    r_bus = _bind_channel_bus(dut, channels["read_data"]) if needs_read else None
    r_channel = AxiRSource(r_bus, clock) if needs_read else None

    stall_by_kind = dict(initial_sink_stall_cycles_by_kind or {})
    if initial_sink_stall_cycles < 0 or any(value < 0 for value in stall_by_kind.values()):
        raise Axi4OutstandingDriveError("initial sink stall length must be nonnegative")
    if set(stall_by_kind) - {"write_address", "write_data", "read_address"}:
        raise Axi4OutstandingDriveError("unknown AXI4 sink kind in stall schedule")

    async def _stall_first_transfer(sink: Any, valid_name: str, cycles: int) -> None:
        """Hold READY low for accepted-source evidence, then release it.

        The delay begins only when the DUT presents VALID. This makes the
        one/short/long stall bins deterministic without assuming when the
        operation microarchitecture will issue its first request.
        """

        remaining = cycles
        while remaining:
            await FallingEdge(clock)
            if int(getattr(dut, valid_name).value):
                remaining -= 1
        # Publish READY before the next accepting edge, not after the sink's
        # next _run iteration; otherwise a requested one-cycle hold lasts two.
        sink.ready.value = 1
        sink.pause = False

    if first_transfer_simultaneous and (
        initial_sink_stall_cycles or any(stall_by_kind.values())
        or write_address_one_cycle_probe
    ):
        raise Axi4OutstandingDriveError(
            "simultaneous first transfer and first-transfer stall are exclusive"
        )

    async def _release_on_first_valid(sink: Any, valid_name: str) -> None:
        from cocotb.triggers import Timer

        while True:
            await RisingEdge(clock)
            await Timer(1, unit="ps")
            if int(getattr(dut, valid_name).value):
                sink.ready.value = 1
                sink.pause = False
                return

    async def _release_after_one_sampled_stall(sink: Any, valid_name: str) -> None:
        from cocotb.triggers import Timer

        while True:
            await RisingEdge(clock)
            await Timer(1, unit="ps")
            if int(getattr(dut, valid_name).value):
                await RisingEdge(clock)
                await FallingEdge(clock)
                sink.ready.value = 1
                sink.pause = False
                return

    stall_tasks = []
    if (initial_sink_stall_cycles or any(stall_by_kind.values())
            or first_transfer_simultaneous or write_address_one_cycle_probe):
        for sink, kind in (
            (aw_channel, "write_address"),
            (w_channel, "write_data"),
            (ar_channel, "read_address"),
        ):
            if sink is None:
                continue
            cycles = stall_by_kind.get(kind, initial_sink_stall_cycles)
            one_cycle_probe = write_address_one_cycle_probe and kind == "write_address"
            if not cycles and not first_transfer_simultaneous and not one_cycle_probe:
                continue
            # Set PAUSE before the channel's own _run task can drive READY.
            # Deferring this assignment into a start_soon task lets the first
            # request escape and stalls a later one instead.
            sink.pause = True
            stall_tasks.append(
                cocotb.start_soon(
                    _release_on_first_valid(sink, str(channels[kind]["valid"]))
                    if first_transfer_simultaneous else
                    _release_after_one_sampled_stall(sink, str(channels[kind]["valid"]))
                    if one_cycle_probe else
                    _stall_first_transfer(sink, str(channels[kind]["valid"]), cycles)
                )
            )

    dimensions = operation.get("dimensions", {})
    inputs = list(operation.get("inputs", []))
    outputs = list(operation.get("outputs", []))
    if any(not isinstance(item.get("memory_mapping"), Mapping) for item in (*inputs, *outputs)):
        raise Axi4OutstandingDriveError("all AXI4 objects need memory_mapping")

    memory = adapter if adapter is not None else OperationMemoryAdapter.load(operation, case, bases)
    expected_read_words = sum(adapter_word_count(memory, b, dimensions) for b in inputs)
    expected_write_words = sum(adapter_word_count(memory, b, dimensions) for b in outputs)
    expected_write_bytes = sum(
        adapter_word_count(memory, binding, dimensions)
        * (int(binding["memory_mapping"]["bus_width_bits"]) // 8)
        for binding in outputs
    )
    if abort_signal_name is not None and (read_error_at is None and write_error_at is None):
        raise Axi4OutstandingDriveError(
            "abort observation requires an injected read or write response error"
        )
    if stop_after is not None and (
        stop_after[0] not in {"read_response", "write_data", "write_response"}
        or stop_after[1] <= 0
        or abort_signal_name is not None
    ):
        raise Axi4OutstandingDriveError(f"invalid AXI4 early-stop target {stop_after!r}")

    read_scheduler = RandomCompletionScheduler(clock, seed=seed, max_extra_cycles=max_extra_cycles)
    write_scheduler = RandomCompletionScheduler(clock, seed=seed, max_extra_cycles=max_extra_cycles)
    # A register-started campaign may need to distinguish "the accepted start
    # produced no memory activity" from "the job ran but never reported
    # completion".  Expose only the already-observed counters through an
    # optional caller-owned mapping; the driver remains the sole writer and
    # no protocol/operation policy leaks into this wire-level module.
    progress = progress_state if progress_state is not None else {}
    progress.update({
        "read_words": 0,
        "write_words": 0,
        "write_bytes": 0,
        "write_requests": 0,
        "write_responses": 0,
    })
    child_tasks: list[Any] = []

    async def _serve_read(ar: Any, sequence: int) -> None:
        arid = int(getattr(ar, "arid", 0))
        addr = int(ar.araddr)
        length = int(getattr(ar, "arlen", 0)) + 1
        size = int(getattr(ar, "arsize", 2))
        burst = int(getattr(ar, "arburst", 1))
        num_bytes = 2 ** size
        mapping = memory.mapping_for_input_address(addr)
        windows = axi_transfer_windows(
            {"addr": addr, "len": length - 1, "size": size, "burst": burst}
        )
        words = [memory.read_bus_word(lower, mapping) for lower, _upper in windows]
        resp = 2 if read_error_at == sequence else 0

        async def _send() -> None:
            for index, word in enumerate(words):
                beat = r_channel._transaction_obj()
                beat.rid = arid
                beat.rdata = word
                beat.rresp = resp
                beat.rlast = int(index == length - 1)
                await r_channel.send(beat)

        await read_scheduler.schedule(arid, _send)

    async def _serve_write(aw: Any, sequence: int) -> None:
        awid = int(getattr(aw, "awid", 0))
        addr = int(aw.awaddr)
        length = int(getattr(aw, "awlen", 0)) + 1
        size = int(getattr(aw, "awsize", 2))
        burst = int(getattr(aw, "awburst", 1))
        num_bytes = 2 ** size
        mapping = memory.mapping_for_output_address(addr)
        bus_bytes = int(mapping["bus_width_bits"]) // 8
        if num_bytes > bus_bytes:
            raise Axi4OutstandingDriveError(
                f"AXI4 transfer size {num_bytes} exceeds bus width {bus_bytes}"
            )
        windows = axi_transfer_windows(
            {"addr": addr, "len": length - 1, "size": size, "burst": burst}
        )
        for lower, upper in windows:
            w = await w_channel.recv()
            active_strobe = axi_lane_mask((lower, upper), bus_bytes)
            strb = int(getattr(w, "wstrb", active_strobe))
            if strb != active_strobe:
                raise Axi4OutstandingDriveError(
                    f"DUT emitted WSTRB={strb:#x}, expected active lanes {active_strobe:#x}"
                )
            memory.write_strobed_bus_word(lower, int(w.wdata), strb, mapping)
            # w_channel is a Sink: recv() only returns after the real wire
            # handshake was sampled, so counting here (unlike the read side
            # below) is safe -- no "queued but not yet on the wire" race.
            progress["write_words"] += 1
            progress["write_bytes"] += strb.bit_count()
        resp = 2 if write_error_at == sequence else 0

        async def _send() -> None:
            beat = b_channel._transaction_obj()
            beat.bid = awid
            beat.bresp = resp
            await b_channel.send(beat)

        await write_scheduler.schedule(awid, _send)

    async def _accept_reads() -> None:
        sequence = 0
        while True:
            ar = await ar_channel.recv()
            sequence += 1
            child_tasks.append(cocotb.start_soon(_serve_read(ar, sequence)))

    async def _accept_writes() -> None:
        sequence = 0
        while True:
            aw = await aw_channel.recv()
            sequence += 1
            progress["write_requests"] += 1
            child_tasks.append(cocotb.start_soon(_serve_write(aw, sequence)))

    async def _count_read_completions() -> None:
        # r_channel is a Source: send() only enqueues, it does not wait for
        # the item to actually reach the wire, so progress must be counted
        # from a direct, independent observation of the real RVALID/RREADY
        # handshake -- exactly the same "never trust queue state as if it
        # were wire state" discipline axi_lite.py's hand-rolled loop uses.
        while True:
            await RisingEdge(clock)
            if int(r_bus.rvalid.value) and int(r_bus.rready.value):
                progress["read_words"] += 1

    async def _count_write_responses() -> None:
        while True:
            await RisingEdge(clock)
            if int(b_bus.bvalid.value) and int(b_bus.bready.value):
                progress["write_responses"] += 1

    read_task = cocotb.start_soon(_accept_reads()) if needs_read else None
    write_task = cocotb.start_soon(_accept_writes()) if needs_write else None
    count_task = cocotb.start_soon(_count_read_completions()) if needs_read else None
    response_task = cocotb.start_soon(_count_write_responses()) if needs_write else None
    try:
        for _ in range(timeout_cycles):
            await RisingEdge(clock)
            if abort_signal_name is not None and int(getattr(dut, abort_signal_name).value):
                break
            if stop_after is not None:
                counter = (
                    "read_words" if stop_after[0] == "read_response"
                    else "write_words" if stop_after[0] == "write_data"
                    else "write_responses"
                )
                if progress[counter] >= stop_after[1]:
                    break
            if (
                progress["read_words"] >= expected_read_words
                and progress["write_bytes"] >= expected_write_bytes
                and (
                    expected_write_bytes == 0
                    or (
                        progress["write_requests"] > 0
                        and progress["write_responses"] >= progress["write_requests"]
                    )
                )
            ):
                break
        else:
            raise Axi4OutstandingDriveError(
                f"AXI4 memory job timed out; reads={progress['read_words']}/{expected_read_words} "
                f"writes={progress['write_words']}/{expected_write_words} minimum beats, "
                f"bytes={progress['write_bytes']}/{expected_write_bytes} "
                f"write_responses={progress['write_responses']}/{progress['write_requests']}"
            )
    finally:
        for task in (read_task, write_task, count_task, response_task):
            if task is not None:
                task.cancel()
        for task in stall_tasks:
            task.cancel()
        for task in child_tasks:
            task.cancel()
        # cocotbext-axi channel constructors start their own _run() tasks.
        # Leaving them alive makes old sinks/sources drive the next job's
        # READY/VALID wires concurrently and silently corrupts coverage.
        for channel in (aw_channel, w_channel, b_channel, ar_channel, r_channel):
            if channel is None:
                continue
            channel.clear_pause_generator()
            if channel._run_cr is not None:
                channel._run_cr.cancel()
                channel._run_cr = None
        # A cancelled multi-beat source may still own a stalled VALID. AXI
        # requires that VALID to remain asserted until transfer or reset; do
        # not withdraw it at cleanup merely because an error/abort ended the
        # job. Release it on the *reset transition* before the next clock edge.
        async def _clear_stalled_valid_on_reset(valid: Any) -> None:
            reset = getattr(dut, reset_signal_name)
            while int(reset.value) != reset_active_value:
                await Edge(reset)
            await Timer(1, unit="ps")
            valid.value = 0

        for bus in (r_bus, b_bus):
            if bus is None:
                continue
            valid, ready = bus.rvalid if bus is r_bus else bus.bvalid, bus.rready if bus is r_bus else bus.bready
            if int(valid.value) and not int(ready.value) and reset_signal_name:
                cocotb.start_soon(_clear_stalled_valid_on_reset(valid))
            else:
                valid.value = 0

    outputs_in_order: list[dict[str, int]] = []
    for binding in outputs:
        for value in memory.read_output_values(binding, dimensions, bases):
            outputs_in_order.append({"payload": value})
    return outputs_in_order


__all__ = [
    "Axi4OutstandingDriveError",
    "RandomCompletionScheduler",
    "execute_axi4_memory_job",
    "serve_axi4_protocol_transactions",
]
