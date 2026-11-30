"""Public-port observation and complete-job execution for residual checkers.

These helpers supply mechanics, not residual assertions or expected traces.
They require the ordinary contract_coverage monitor and a running caller clock.
"""
from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
import inspect
import json
from typing import Any


class RuntimeEvidenceError(AssertionError):
    """The requested evidence cannot be collected safely."""


def public_trace_cycle_budget(*, phases: Mapping[str, int], tail_cycles: int = 3,
                              priming_cycles: int = 1) -> int:
    """Sum caller-declared scenario bounds; this is NOT a DUT latency claim.

    Include repeated waits/transfers at their worst-case multiplicity. This
    helper cannot prove that arbitrary coroutine code respects those bounds.
    """
    if not isinstance(phases, Mapping) or not phases:
        raise RuntimeEvidenceError('phases must be a nonempty name-to-cycle-budget mapping')
    for name, cycles in phases.items():
        if not isinstance(name, str) or not name.strip():
            raise RuntimeEvidenceError('phase names must be nonempty strings')
        _integer(cycles, f'phases[{name!r}]', 0)
    return (sum(phases.values()) + _integer(tail_cycles, 'tail_cycles', 1)
            + _integer(priming_cycles, 'priming_cycles', 1))


class PublicTraceProgress:
    """Measured trace diagnostics plus caller-labelled phases, not coverage.

    Optional handshakes map labels to exact (valid, ready) public names. Optional
    reset_levels gate those handshake counts while a declared reset is active.
    Neither signal changes nor a phase label establish completed work.
    """

    def __init__(self, *, handshakes: Mapping[str, Sequence[str]] | None = None,
                 reset_levels: Mapping[str, int] | None = None):
        self.handshakes = dict(handshakes or {})
        self.reset_levels = dict(reset_levels or {})
        for label, pair in self.handshakes.items():
            if (not isinstance(label, str) or not label.strip() or
                    not isinstance(pair, (list, tuple)) or len(pair) != 2 or
                    any(not isinstance(name, str) or not name.isidentifier() for name in pair)):
                raise RuntimeEvidenceError('handshakes must map labels to (valid_name, ready_name) pairs')
        if any(not isinstance(name, str) or not name.isidentifier() or type(level) is not int
               or level not in (0, 1) for name, level in self.reset_levels.items()):
            raise RuntimeEvidenceError('reset_levels must map public names to active level 0 or 1')
        self._begin()

    def _begin(self) -> None:
        self.cycles = 0
        self.phase_name = 'priming'
        self.phase_start = 0
        self.phase_cycles: dict[str, int] = {}
        self.last_snapshot: dict[str, int] = {}
        self.last_signal_change_cycle: int | None = None
        self.reset_cycles = 0
        self.channels = {label: dict(accepted=0, stalled=0, current_stall=0,
                                    longest_stall=0, last_accept_cycle=None)
                         for label in self.handshakes}

    def phase(self, name: str) -> None:
        """Label the current stimulus phase; labels are caller-supplied evidence."""
        if not isinstance(name, str) or not name.strip():
            raise RuntimeEvidenceError('phase name must be a nonempty string')
        self.phase_name, self.phase_start = name, self.cycles

    def _validate_names(self, names: Sequence[str]) -> None:
        required = set(self.reset_levels)
        required.update(name for pair in self.handshakes.values() for name in pair)
        if missing := required - set(names):
            raise RuntimeEvidenceError(f'progress signals must be captured public names: {sorted(missing)}')

    def _sample(self, snapshot: Mapping[str, int]) -> None:
        self.cycles += 1
        self.phase_cycles[self.phase_name] = self.phase_cycles.get(self.phase_name, 0) + 1
        if self.last_snapshot and snapshot != self.last_snapshot:
            self.last_signal_change_cycle = self.cycles
        self.last_snapshot = dict(snapshot)
        reset = any(snapshot[name] == level for name, level in self.reset_levels.items())
        self.reset_cycles += int(reset)
        for label, (valid, ready) in self.handshakes.items():
            row = self.channels[label]
            accepted = not reset and snapshot[valid] == 1 and snapshot[ready] == 1
            stalled = not reset and snapshot[valid] == 1 and snapshot[ready] == 0
            row['accepted'] += int(accepted)
            row['stalled'] += int(stalled)
            row['current_stall'] = row['current_stall'] + 1 if stalled else 0
            row['longest_stall'] = max(row['longest_stall'], row['current_stall'])
            if accepted:
                row['last_accept_cycle'] = self.cycles

    def snapshot(self) -> dict[str, Any]:
        return dict(observed_cycles=self.cycles, caller_phase=self.phase_name,
                    phase_elapsed_cycles=self.cycles - self.phase_start,
                    phase_cycles=dict(self.phase_cycles), reset_cycles=self.reset_cycles,
                    last_signal_change_cycle=self.last_signal_change_cycle,
                    handshakes={label: dict(row) for label, row in self.channels.items()},
                    last_snapshot=dict(self.last_snapshot))


def _trace_timeout_message(timeout_cycles: int, tail_cycles: int, stimulus_finished: bool) -> str:
    phase = 'post-stimulus tail' if stimulus_finished else 'unfinished stimulus'
    return (f'PUBLIC_TRACE_TIMEOUT: cycle budget {timeout_cycles} exhausted during {phase}; '
            f'tail_cycles={tail_cycles}. This outer budget includes priming, reset/preload, '
            'all nested stimulus waits and drain, plus the observation tail. Do not size it '
            'for compute alone or await a stalled producer before issuing its intended abort/reset. '
            'This is a test-resource timeout, not an inferred RTL latency violation.')


def _integer(value: int, name: str, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        raise RuntimeEvidenceError(f"{name} must be an integer >= {minimum}")
    return value


async def capture_public_port_trace(
    dut: Any,
    clock_name: str,
    signal_names: Sequence[str],
    stimulus: Awaitable[Any],
    *,
    timeout_cycles: int = 4096,
    tail_cycles: int = 3,
    settle_timer_ps: int = 2,
    progress: PublicTraceProgress | None = None,
) -> dict[str, Any]:
    """Observe one rising-edge domain before/during/after a stimulus coroutine.

    Each cycle_trace item is a flat {exact_public_signal_name: raw_unsigned_int}
    snapshot at FallingEdge + settle_timer_ps + ReadOnly, before the next
    accepting rising edge. No trigger/acceptance or expected values are invented.
    The observer is primed before stimulus starts. A finite clock-cycle watchdog
    bounds stimulus and tail; the enclosing cocotb test must also have a wall-time
    timeout, since a stopped clock cannot advance a cycle watchdog.
    Successful return leaves ReadOnly before handing control back, so the caller
    may immediately invoke its next source driver. Captured snapshots are not
    changed by this one-picosecond post-observation scheduling transition.
    """
    try:
        _integer(timeout_cycles, "timeout_cycles", 1)
        _integer(tail_cycles, "tail_cycles", 1)
        _integer(settle_timer_ps, "settle_timer_ps", 1)
        if tail_cycles >= timeout_cycles:
            raise RuntimeEvidenceError("tail_cycles must be less than timeout_cycles")
        if not isinstance(signal_names, Sequence) or isinstance(signal_names, (str, bytes)) or not signal_names:
            raise RuntimeEvidenceError("signal_names must be a nonempty sequence of public names")
        names = tuple(signal_names)
        if any(not isinstance(n, str) or not n.isidentifier() for n in names) or len(names) != len(set(names)):
            raise RuntimeEvidenceError("signal_names must be unique top-level identifiers")
        if not isinstance(clock_name, str) or not clock_name.isidentifier():
            raise RuntimeEvidenceError("clock_name must be a top-level identifier")
        clock = getattr(dut, clock_name)
        handles = {name: getattr(dut, name) for name in names}
        if progress is not None and not isinstance(progress, PublicTraceProgress):
            raise RuntimeEvidenceError('progress must be a PublicTraceProgress instance')
        measured = progress if progress is not None else PublicTraceProgress()
        measured._validate_names(names)
        measured._begin()
        if not inspect.iscoroutine(stimulus) or inspect.getcoroutinestate(stimulus) != inspect.CORO_CREATED:
            raise RuntimeEvidenceError("pass an unstarted coroutine, not an already scheduled stimulus Task")
    except BaseException:
        if inspect.iscoroutine(stimulus):
            stimulus.close()
        raise

    import cocotb
    from cocotb.triggers import Event, FallingEdge, First, ReadOnly, Timer

    primed, finished = Event(), Event()
    trace: list[dict[str, int]] = []

    async def observe() -> None:
        remaining = tail_cycles
        for _ in range(timeout_cycles):
            await FallingEdge(clock)
            await Timer(settle_timer_ps, unit="ps")
            await ReadOnly()
            trace.append({name: int(handle.value) for name, handle in handles.items()})
            measured._sample(trace[-1])
            primed.set()
            if finished.is_set():
                remaining -= 1
                if remaining == 0:
                    return
        raise RuntimeEvidenceError(_trace_timeout_message(timeout_cycles, tail_cycles, finished.is_set())
                                   + ' Measured progress (not coverage): '
                                   + json.dumps(measured.snapshot(), sort_keys=True))

    async def execute() -> Any:
        await primed.wait()
        # Leave ReadOnly before any user stimulus writes a port.
        await Timer(1, unit="ps")
        measured.phase('stimulus')
        result = await stimulus
        finished.set()
        measured.phase('observation_tail')
        return result

    observer = cocotb.start_soon(observe())
    worker = cocotb.start_soon(execute())
    try:
        await First(observer, worker)
        if observer.done():
            observer.result()  # propagate timeout or invalid port observations
            if not worker.done():
                raise RuntimeEvidenceError("PUBLIC_TRACE_TIMEOUT: stimulus did not complete")
        result = await worker
        await observer
        # The observer completes in ReadOnly. Do not leak that scheduler phase
        # into a following driver, which may legitimately initialize inputs.
        await Timer(1, unit="ps")
        return {"cycle_trace": trace, "stimulus_result": result,
                "sampling": "pre_accepting_rising_edge", "signal_names": names,
                "progress": measured.snapshot()}
    finally:
        for task in (worker, observer):
            if not task.done():
                task.cancel()
        # If observer failed before execute reached the supplied coroutine.
        if inspect.iscoroutine(stimulus) and inspect.getcoroutinestate(stimulus) == inspect.CORO_CREATED:
            stimulus.close()


async def execute_checked_ready_valid_job(
    dut: Any,
    clock_name: str,
    operation: Mapping[str, Any],
    stimulus: Mapping[str, Any],
    *,
    label: str = "residual_activation_job",
    timeout_cycles: int = 4096,
    first_input_lead_cycles: int = 0,
    output_stall_cycles: int = 0,
) -> str:
    """Execute one canonical job, await real completion, then record its evidence.

    Uses the existing code-owned golden, wire drivers, signed decode and
    completion-aware ledger. Caller owns Clock/reset and any residual assertion.
    first_input_lead_cycles > 0 presents the first input before the command;
    otherwise inputs follow accepted command order. These are traffic mechanics,
    not a fixed implementation of any requested temporal property.
    """
    from multigent.verifier_tool.orchestration.campaign import (
        _beats, _channel, _expected_elements, _record_case, _wait_status_pulse,
    )
    from multigent.verifier_tool.protocol.components.ready_valid.driver import drive_protocol_transfers, collect_protocol_transfers
    from multigent.verifier_tool.lifecycle.components.command.driver import drive_accepted_command
    from multigent.verifier_tool.operation.stimulus.stimulus_generator import evaluate_canonical_operation

    _integer(timeout_cycles, "timeout_cycles", 1)
    _integer(first_input_lead_cycles, "first_input_lead_cycles", 0)
    _integer(output_stall_cycles, "output_stall_cycles", 0)
    if first_input_lead_cycles and output_stall_cycles:
        raise RuntimeEvidenceError("combined input-lead/output-stall schedule is not supported")
    if not isinstance(label, str) or not label:
        raise RuntimeEvidenceError("label must be nonempty")
    if any(binding.get("protocol_profile") != "ready_valid" or binding.get("memory_mapping")
           for binding in [*operation.get("inputs", []), *operation.get("outputs", [])]):
        raise RuntimeEvidenceError("checked ready/valid job requires serialized ready_valid objects, not memory traffic")
    case = {"stimulus": dict(stimulus), "expected": evaluate_canonical_operation(operation, stimulus),
            "kind": "directed", "label": label}
    inputs, outputs = list(operation.get("inputs", [])), list(operation.get("outputs", []))
    commands = list(operation.get("lifecycle", {}).get("job_accept_channels", []))
    if not inputs or len(outputs) != 1 or len(commands) != 1 or not commands[0].get("legal_values"):
        raise RuntimeEvidenceError("checked job requires inputs, one serialized output and one legal command channel")
    input_beats = [(_channel(binding), _beats(binding, stimulus[str(binding["data_object"])])) for binding in inputs]
    import cocotb
    from cocotb.triggers import FallingEdge, RisingEdge, Timer
    clock = getattr(dut, clock_name)
    tasks = []
    collector = cocotb.start_soon(collect_protocol_transfers(dut, clock_name, _channel(outputs[0]),
        count=_expected_elements(outputs[0], operation.get("dimensions", {})),
        until_last="last" in outputs[0].get("signals", {}),
        initial_valid_stall_cycles=output_stall_cycles, timeout_cycles=timeout_cycles))
    tasks.append(collector)
    try:
        producer = None
        if first_input_lead_cycles:
            channel, beats = input_beats[0]
            producer = cocotb.start_soon(drive_protocol_transfers(dut, clock_name, channel, beats, timeout_cycles=timeout_cycles))
            tasks.append(producer)
            remaining = first_input_lead_cycles
            for _ in range(timeout_cycles):
                await FallingEdge(clock)
                await Timer(2, unit="ps")
                valid = int(getattr(dut, channel["valid"]).value)
                ready = int(getattr(dut, channel["ready"]).value)
                if valid and ready:
                    raise RuntimeEvidenceError("pre-command input was accepted before the command")
                await RisingEdge(clock)
                if valid:
                    remaining -= 1
                    if not remaining:
                        break
            else:
                raise RuntimeEvidenceError("pre-command input lead was not observed within budget")
        await drive_accepted_command(dut, clock_name, commands[0], int(commands[0]["legal_values"][0]), timeout_cycles=timeout_cycles)
        if producer is not None:
            await producer
        for channel, beats in input_beats[1 if producer is not None else 0:]:
            await drive_protocol_transfers(dut, clock_name, channel, beats, timeout_cycles=timeout_cycles)
        observed = await collector
        await _wait_status_pulse(dut, clock_name, operation.get("lifecycle", {}).get("status_bindings", {}),
            "completion", timeout_cycles=timeout_cycles, require_runtime_completion=True)
        return _record_case(operation, case, observed)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
