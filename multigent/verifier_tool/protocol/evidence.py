"""Reusable runtime evidence capture for contract-defined protocol events.

The Architect owns event meaning and signal bindings.  This module owns the
mechanical act of sampling those bindings from a running DUT.  Contract-local
Verifier code may classify the returned evidence, but it must never reconstruct
an equivalent-looking trace from planned stimulus.
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
from typing import Any

from multigent.verifier_tool.pool.role_pool.protocol_semantics import (
    evaluate_protocol_expression,
    expression_signals,
)


class ProtocolEvidenceError(AssertionError):
    """A contract-defined runtime trace cannot be captured safely."""


def _handle(dut: Any, name: str) -> Any:
    try:
        return getattr(dut, name)
    except AttributeError as exc:
        raise ProtocolEvidenceError(
            f"DUT is missing protocol-evidence signal {name!r}"
        ) from exc


def _transaction_expressions(transaction: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    result: dict[str, Mapping[str, Any]] = {}
    for name in (
        "presented", "ready", "accepted", "stalled", "completed", "success", "error"
    ):
        expression = transaction.get(name)
        if isinstance(expression, Mapping):
            result[name] = expression
    return result


class ProtocolEventTraceRecorder:
    """Classify real per-cycle snapshots using one compiled transaction model."""

    def __init__(
        self,
        profile: Mapping[str, Any],
        transaction: Mapping[str, Any],
        signal_names: Sequence[str] = (),
    ) -> None:
        expressions = _transaction_expressions(transaction)
        if "accepted" not in expressions:
            raise ProtocolEvidenceError("compiled transaction lacks an accepted expression")
        self.profile = profile
        self.transaction = transaction
        self.expressions = expressions
        cancellation = profile.get("cancellation", {})
        cancellation_expression = (
            cancellation.get("trigger") if isinstance(cancellation, Mapping) else None
        )
        self.cancellation_expression = (
            cancellation_expression
            if isinstance(cancellation_expression, Mapping)
            else None
        )
        required = {
            name
            for expression in (
                *expressions.values(),
                *(
                    (self.cancellation_expression,)
                    if self.cancellation_expression is not None
                    else ()
                ),
            )
            for name in expression_signals(expression)
        }
        required.update(map(str, transaction.get("content", ())))
        required.update(map(str, signal_names))
        self.signal_names = tuple(sorted(required))
        self.cycle_trace: list[dict[str, Any]] = []
        self.transaction_trace: list[dict[str, Any]] = []
        self.outstanding = 0

    def sample(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Record one simulator-derived snapshot and return its cycle record."""

        missing = sorted(set(self.signal_names) - set(snapshot))
        if missing:
            raise ProtocolEvidenceError(
                f"runtime protocol snapshot omits required signal(s) {missing}"
            )
        signals = {name: int(snapshot[name]) for name in self.signal_names}
        events = {
            name: bool(evaluate_protocol_expression(expression, signals))
            for name, expression in self.expressions.items()
        }
        cancelled = bool(
            self.cancellation_expression is not None
            and evaluate_protocol_expression(self.cancellation_expression, signals)
        )
        events["cancelled"] = cancelled
        cycle = len(self.cycle_trace)
        record = {"cycle": cycle, "signals": signals, "events": events}
        self.cycle_trace.append(record)

        before = self.outstanding
        if events.get("accepted"):
            self.outstanding += 1
            self.transaction_trace.append(
                {
                    "cycle": cycle,
                    "event": "accepted",
                    "signals": dict(signals),
                    "outstanding_before": before,
                    "outstanding_after": self.outstanding,
                }
            )
            before = self.outstanding
        if events.get("completed"):
            self.outstanding = max(0, self.outstanding - 1)
            outcome = (
                "error" if events.get("error") else "success"
                if events.get("success") else "completed"
            )
            self.transaction_trace.append(
                {
                    "cycle": cycle,
                    "event": outcome,
                    "signals": dict(signals),
                    "outstanding_before": before,
                    "outstanding_after": self.outstanding,
                }
            )
            before = self.outstanding
        if cancelled and self.outstanding:
            self.outstanding = 0
            self.transaction_trace.append(
                {
                    "cycle": cycle,
                    "event": "cancelled",
                    "signals": dict(signals),
                    "outstanding_before": before,
                    "outstanding_after": 0,
                }
            )
        return record

    def evidence(self, *, stimulus_result: Any = None) -> dict[str, Any]:
        """Return the stable extension-facing evidence object."""

        return {
            "cycle_trace": list(self.cycle_trace),
            "transaction_trace": list(self.transaction_trace),
            "stimulus_result": stimulus_result,
            "observation_clock": self.profile.get("clock", {}).get("signal"),
            "sampling": "pre_accepting_rising_edge",
        }


async def capture_protocol_event_trace(
    dut: Any,
    profile: Mapping[str, Any],
    transaction: Mapping[str, Any],
    stimulus: Awaitable[Any],
    *,
    signal_names: Sequence[str] = (),
    tail_cycles: int = 1,
    settle_timer_ps: int = 2,
) -> dict[str, Any]:
    """Run stimulus while collecting real cycle and transaction evidence.

    The caller starts the clock.  This function starts its observer before the
    supplied stimulus coroutine, samples after every falling edge, waits a small
    tail window, and then returns both trace forms required by extension bundles.
    ``signal_names`` may include cross-protocol fields in addition to the event
    model's own dependencies.
    """

    evidence = await capture_protocol_event_traces(
        dut,
        {"default": (profile, transaction)},
        stimulus,
        signal_names=signal_names,
        tail_cycles=tail_cycles,
        settle_timer_ps=settle_timer_ps,
    )
    return evidence["default"]


async def capture_protocol_event_traces(
    dut: Any,
    bindings: Mapping[str, tuple[Mapping[str, Any], Mapping[str, Any]]],
    stimulus: Awaitable[Any],
    *,
    signal_names: Sequence[str] = (),
    tail_cycles: int = 1,
    settle_timer_ps: int = 2,
) -> dict[str, dict[str, Any]]:
    """Prime each declared clock observer before one unstarted stimulus.

    Samples stay in their original pre-accepting-edge phase. Successful return
    leaves ReadOnly, including through the singular adapter. Failures propagate,
    unfinished observers/workers are cancelled, and unstarted coroutines close.
    """
    import inspect

    try:
        if not isinstance(bindings, Mapping) or not bindings:
            raise ProtocolEvidenceError("protocol evidence bindings must be nonempty")
        if any(not isinstance(name, str) or not name for name in bindings):
            raise ProtocolEvidenceError("protocol evidence binding names must be nonempty strings")
        if type(tail_cycles) is not int or tail_cycles < 0:
            raise ProtocolEvidenceError("tail_cycles must be a nonnegative integer")
        if type(settle_timer_ps) is not int or settle_timer_ps < 1:
            raise ProtocolEvidenceError("settle_timer_ps must be a positive integer")
        if (not isinstance(signal_names, Sequence) or isinstance(signal_names, (str, bytes))
                or any(not isinstance(name, str) or not name.isidentifier() for name in signal_names)
                or len(signal_names) != len(set(signal_names))):
            raise ProtocolEvidenceError("signal_names must be unique public top-level identifiers")
        prepared = {}
        for name, binding in bindings.items():
            if not isinstance(binding, tuple) or len(binding) != 2:
                raise ProtocolEvidenceError(f"protocol evidence binding {name!r} must be a (profile, transaction) tuple")
            profile, transaction = binding
            if not isinstance(profile, Mapping) or not isinstance(transaction, Mapping):
                raise ProtocolEvidenceError("profile and transaction must be mappings")
            clock = profile.get("clock", {})
            if not isinstance(clock, Mapping) or clock.get("edge") != "rising":
                raise ProtocolEvidenceError(f"protocol evidence binding {name!r} requires a rising-edge clock")
            clock_name = clock.get("signal")
            if not isinstance(clock_name, str) or not clock_name.isidentifier():
                raise ProtocolEvidenceError("clock must name a public top-level signal")
            recorder = ProtocolEventTraceRecorder(profile, transaction, signal_names)
            handles = {signal: _handle(dut, signal) for signal in recorder.signal_names}
            prepared[name] = (_handle(dut, clock_name), recorder, handles)
        if not inspect.iscoroutine(stimulus) or inspect.getcoroutinestate(stimulus) != inspect.CORO_CREATED:
            raise ProtocolEvidenceError("pass an unstarted stimulus coroutine, not an already scheduled Task")
    except BaseException:
        if inspect.iscoroutine(stimulus):
            stimulus.close()
        raise

    import cocotb
    from cocotb.triggers import Event, FallingEdge, First, ReadOnly, Timer

    done = Event()
    primed = {name: Event() for name in prepared}

    async def observe(name, clock_signal, recorder, handles):
        remaining_tail = None
        while True:
            await FallingEdge(clock_signal)
            await Timer(settle_timer_ps, unit="ps")
            await ReadOnly()
            recorder.sample({signal: int(handle.value) for signal, handle in handles.items()})
            primed[name].set()
            if done.is_set():
                if remaining_tail is None:
                    remaining_tail = max(1, tail_cycles)
                remaining_tail -= 1
                if remaining_tail == 0:
                    return

    async def execute():
        for event in primed.values():
            await event.wait()
        await Timer(1, unit="ps")  # Leave the last observer's ReadOnly phase.
        result = await stimulus
        done.set()
        return result

    observers = [cocotb.start_soon(observe(name, *values)) for name, values in prepared.items()]
    worker = cocotb.start_soon(execute())
    try:
        await First(worker, *observers)
        for observer in observers:
            if observer.done():
                observer.result()
        stimulus_result = await worker
        for observer in observers:
            await observer
        await Timer(1, unit="ps")  # Writable-return guarantee.
        return {name: recorder.evidence(stimulus_result=stimulus_result)
                for name, (_, recorder, _) in prepared.items()}
    finally:
        for task in [worker, *observers]:
            if not task.done():
                task.cancel()
        if inspect.getcoroutinestate(stimulus) == inspect.CORO_CREATED:
            stimulus.close()


__all__ = [
    "ProtocolEvidenceError",
    "ProtocolEventTraceRecorder",
    "capture_protocol_event_trace",
    "capture_protocol_event_traces",
]
