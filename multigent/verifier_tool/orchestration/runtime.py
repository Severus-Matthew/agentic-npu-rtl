"""Runtime functional coverage collected from DUT signal observations.

Generated cocotb tests use :func:`contract_coverage` as a decorator. The saved
TB owns the single clock observer and visible protocol assertions. This module
only turns its immutable snapshots into cocotb-coverage samples and reports.
"""

from __future__ import annotations

import atexit
import ast
from copy import deepcopy
import functools
import hashlib
import itertools
import json
import linecache
import os
import re
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence

from cocotb_coverage.coverage import coverage_db

from multigent.verifier_tool.orchestration.cocotb_model import ContractCocotbCoverageModel
from multigent.verifier_tool.pool.diagnostics import blockers_of, summarize_feature_automation
from multigent.verifier_tool.operation.coverage.sampling import OperationSamplingError, OperationSamplingMonitor
from multigent.verifier_tool.protocol._shared.address_coverage import address_alignment_bins
from multigent.verifier_tool.protocol.components.apb.completion_diagnostics import APBCompletionDiagnostics
from multigent.verifier_tool.protocol.coverage.runtime import ProtocolCoverageMonitor
from multigent.verifier_tool.lifecycle.coverage.runtime import LifecycleCoverageMonitor
from multigent.verifier_tool.lifecycle.components.command.legality import command_events_for_attribution
from multigent.verifier_tool.lifecycle.components.reset.coverage import reset_signal_bins
from multigent.verifier_tool.lifecycle.components.status.coverage import completion_bins, error_signal_bins
from multigent.verifier_tool.pool.operation_metadata import (
    ReadyValidCaptureAdapter,
    ProtocolAdapterError,
    assemble_canonical_job,
    classify_checked_operations,
)
from multigent.verifier_tool.pool.role_pool.protocol_semantics import (
    evaluate_protocol_expression,
)
from multigent.verifier_tool.operation.stimulus import evaluate_canonical_operation
from multigent.verifier_tool.components.local import LocalComponentRegistry, ComponentExtensionError
from multigent.verifier_tool.components.observation import OperationObservationAdapters
_TRACKER_IDS = itertools.count()


class CoverageRuntimeError(AssertionError):
    """A monitored contract assertion failed or coverage setup is invalid."""


@dataclass(frozen=True)
class ContractSnapshot(Mapping[str, int]):
    """One immutable, same-event observation of the declared DUT interface."""

    data: Mapping[str, int]
    signal_widths: Mapping[str, int]

    def __getitem__(self, key: str) -> int:
        return self.data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.data)

    def __len__(self) -> int:
        return len(self.data)

    @property
    def widths(self) -> Mapping[str, int]:
        return self.signal_widths


def _integer(handle: Any, signal_name: str) -> int:
    try:
        value = handle.value
        if hasattr(value, "to_unsigned"):
            return int(value.to_unsigned())
        return int(value)
    except Exception as exc:
        raise CoverageRuntimeError(
            f"Cannot read a definite integer from signal {signal_name!r}: {exc}"
        ) from exc


def capture_contract_snapshot(
    dut: Any, signal_names: tuple[str, ...] | list[str]
) -> ContractSnapshot:
    """Read each declared top-level signal exactly once at the caller's event."""

    values: dict[str, int] = {}
    widths: dict[str, int] = {}
    for raw_name in signal_names:
        name = str(raw_name)
        if not hasattr(dut, name):
            raise CoverageRuntimeError(
                f"Contract snapshot references missing top-level signal {name!r}"
            )
        handle = getattr(dut, name)
        values[name] = _integer(handle, name)
        try:
            width = len(handle)
        except (TypeError, AttributeError):
            width = 0
        widths[name] = int(width) if isinstance(width, int) and width > 0 else 0
    return ContractSnapshot(
        data=MappingProxyType(values), signal_widths=MappingProxyType(widths)
    )


def _evidence_snapshot(snapshot: Mapping[str, int] | None) -> dict[str, Any]:
    """Keep exact small values and bounded-prompt-friendly wide values on disk."""

    if snapshot is None:
        return {}
    result: dict[str, Any] = {}
    for name, value in snapshot.items():
        integer = int(value)
        if integer.bit_length() <= 128:
            result[str(name)] = integer
        else:
            # The complete hexadecimal value remains in the run artifact. The
            # Debugger's string bounder can shorten it without losing its ends.
            result[str(name)] = f"0x{integer:x}"
    return result


def _signal_names_from_bindings(
    obligations: Any,
) -> tuple[str, ...]:
    """Derive only actual signal references for small plans without a monitor."""

    names: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, str) and value:
            names.add(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                add(item)

    for obligation in obligations:
        bindings = obligation.get("bindings", {})
        if obligation.get("template") != "operation_coverpoint":
            for key in (
                "signal",
                "valid",
                "ready",
                "payload",
                "metadata",
                "last",
                "keep",
                "transaction_id",
                "address",
                "length",
                "size",
            ):
                add(bindings.get(key))
            continue
        sampling = bindings.get("sampling", {})
        for field in sampling.get("fields", {}).values():
            if isinstance(field, Mapping):
                add(field.get("signal"))
        for guard in sampling.get("guards", []):
            if isinstance(guard, Mapping) and isinstance(guard.get("field"), Mapping):
                add(guard["field"].get("signal"))
        channel = sampling.get("channel", {})
        if isinstance(channel, Mapping):
            add(channel.get("valid"))
            add(channel.get("ready"))
    return tuple(sorted(names))


def _related_signal_names(
    detail: str, snapshot: ContractSnapshot | None
) -> list[str]:
    match = re.search(r"related_signals=(\([^;]+\));", detail)
    if match:
        try:
            names = ast.literal_eval(match.group(1))
        except (SyntaxError, ValueError):
            names = ()
        if isinstance(names, tuple) and all(isinstance(name, str) for name in names):
            return list(names)
    return sorted(snapshot.keys()) if snapshot else []


class InterfaceCoverageTracker:
    """Evaluate machine-generated interface bins from sampled DUT signals."""

    def __init__(
        self,
        plan: Mapping[str, Any],
        report_path: Path | None = None,
        stimulus_ledger_path: Path | None = None,
    ) -> None:
        self.plan = dict(plan)
        self.report_path = report_path
        self.stimulus_ledger_path = stimulus_ledger_path
        self.obligations = {
            str(item["id"]): dict(item) for item in self.plan.get("obligations", [])
        }
        self.coverage_namespace = f"contract_runtime_{next(_TRACKER_IDS)}"
        self.solver_reachability: list[dict[str, Any]] = []
        # This is the direct equivalent of elaborating SystemVerilog covergroups:
        # the frozen plan creates concrete cocotb-coverage CoverPoint/CoverCross
        # objects before simulation starts.
        self.coverage_model = ContractCocotbCoverageModel(
            self.plan, self.coverage_namespace
        )
        try:
            self.operation_monitor = OperationSamplingMonitor(self.plan, self._signal, self._signal_width)
        except OperationSamplingError as exc:
            raise CoverageRuntimeError(str(exc)) from exc
        self.protocol_adapter = ReadyValidCaptureAdapter(
            self.plan.get("interface_contract", {})
        )
        self.protocol_coverage_monitor = ProtocolCoverageMonitor(self.plan)
        self.lifecycle_coverage_monitor = LifecycleCoverageMonitor(self.plan)
        stall_pairs = {
            (
                str(item.get("bindings", {}).get("valid", "")),
                str(item.get("bindings", {}).get("ready", "")),
            )
            for item in self.plan.get("obligations", [])
            if item.get("template") == "stall_stability"
            and item.get("bindings", {}).get("valid")
            and item.get("bindings", {}).get("ready")
        }
        missing_stall_pairs = sorted(
            {
                (
                    str(point["bindings"]["sampling"]["channel"]["valid"]),
                    str(point["bindings"]["sampling"]["channel"]["ready"]),
                )
                for point in self.operation_monitor.points.values()
                if point["bindings"]["sampling"]["template"] == "channel_stall"
            }
            - stall_pairs
        )
        if missing_stall_pairs:
            raise CoverageRuntimeError(
                "channel_stall operation coverage requires the matching code-owned "
                f"stall_stability channel: {missing_stall_pairs}"
            )
        self.samples = 0
        self.operation_samples = 0
        self.directed_operation_samples = 0
        self.randomized_operation_samples = 0
        self.stimulus_records: list[dict[str, Any]] = []
        self.directed_stimuli = 0
        self.randomized_stimuli = 0
        self._stimulus_by_id: dict[str, dict[str, Any]] = {}
        self._stimulus_sequence = 0
        self._current_test = "unknown_test"
        self._bin_hits_at_last_stimulus: dict[str, int] = {}
        self.assertion_failures: list[str] = []
        self.execution_failures: list[str] = []
        self._previous_values: dict[str, int] = {}
        self._stall_observations: dict[str, list[int]] = {}
        self._completion_events: dict[str, int] = {}
        self._completion_count_at_last_record = 0
        self._error_seen: set[str] = set()
        self.signal_names = tuple(map(str, self.plan.get("monitor", {}).get("signals", [])))
        if not self.signal_names:
            self.signal_names = _signal_names_from_bindings(self.obligations.values())
        self._recent_snapshots: deque[dict[str, Any]] = deque(maxlen=8)
        self._last_snapshot: ContractSnapshot | None = None
        self.failure_records: list[dict[str, Any]] = []
        self._closed = False
        self.reset_epoch = 0
        self._reset_active_previous = False
        self._test_start_samples = 0
        self.component_registry = LocalComponentRegistry({})
        self.observation_adapters = OperationObservationAdapters({}, self.component_registry)
        self._component_test_reports: list[dict[str, Any]] = []

    def bind_components(self, namespace: Mapping[str, Any]) -> None:
        """Connect only this test's local components; retain all builtin monitors."""
        self.component_registry = LocalComponentRegistry(namespace)
        self.observation_adapters = OperationObservationAdapters(namespace, self.component_registry)

    def _consume_observed_objects(self, operation, direction, planned_inputs=None):
        key = 'inputs' if direction == 'input' else 'outputs'
        retained = dict(operation)
        retained[key] = [b for b in operation.get(key, []) if not self.observation_adapters.handles(operation, b)]
        try:
            values = (self.protocol_adapter.consume_operation_inputs(retained, planned_inputs)
                      if direction == 'input' else self.protocol_adapter.consume_operation_outputs(retained))
            for binding in operation.get(key, []):
                if self.observation_adapters.handles(operation, binding):
                    values[str(binding['data_object'])] = self.observation_adapters.decode(operation, binding, direction=direction)
                    evidence = self.observation_adapters.pending[(str(operation['operation_name']), str(binding['data_object']))]
                    if binding.get('protocol_profile') == 'ready_valid' and not evidence['retained_input_history']:
                        required = {int(event['acceptance_event_sequence']) for event in self.protocol_adapter.events.get(str(binding.get('channel', '')), [])}
                        selected = {int(row['event_sequence']) for row in evidence['source_samples']}
                        if selected != required:
                            raise ComponentExtensionError('Custom ready/valid observation adapter must account for exactly all code-owned accepted transfers; extra or missing traffic cannot be hidden by sample selection')
            return values
        except ComponentExtensionError as exc:
            raise CoverageRuntimeError(str(exc)) from exc

    def begin_test(self, test_name: str | None = None) -> None:
        """Reset monitor history that must never leak across cocotb tests.

        Coverage hits and operation counts intentionally remain process-wide.  Stall,
        edge, and recovery state describe one continuous test waveform, however, so
        carrying them into the next independently reset test creates false protocol
        failures.
        """

        if self.component_registry.specs or self.component_registry.calls:
            self._component_test_reports.append({'test': self._current_test, **self.component_registry.report()})
        self.bind_components({})
        self.operation_monitor.reset()
        self.protocol_adapter.reset()
        self.protocol_coverage_monitor.reset()
        self.lifecycle_coverage_monitor.reset()
        self._previous_values.clear()
        self._error_seen.clear()
        self._recent_snapshots.clear()
        self._last_snapshot = None
        self._test_start_samples = self.samples
        # Completion counts are disposition evidence for one test, not global
        # coverage totals. A failed/aborted previous test must not donate an
        # unrecorded completion to the next independently reset campaign.
        self._completion_events.clear()
        self._completion_count_at_last_record = 0
        self._reset_active_previous = False
        if test_name:
            self._current_test = str(test_name)

    def completion_event_count(self, signal_names: Sequence[str]) -> int:
        """Return sampled rising completion events for the selected signals.

        Campaign code uses this as an explicit monitor acknowledgement before
        recording a checked job.  It avoids treating cocotb task ordering or a
        guessed delay as proof that the shared lifecycle ledger saw the pulse.
        """

        selected = set(map(str, signal_names))
        obligation_ids = (
            obligation_id
            for obligation_id, obligation in self.obligations.items()
            if obligation.get("template") == "completion_behavior"
            and str(obligation.get("bindings", {}).get("signal", "")) in selected
        )
        return sum(self._completion_events.get(identity, 0) for identity in obligation_ids)

    def end_test(self) -> None:
        """Reject a vacuous monitor interval, then discard temporal state."""

        if self.samples <= self._test_start_samples:
            raise CoverageRuntimeError(
                "runtime.monitor_activity: generated monitor observed no contract sampling edge"
            )
        operation_channels = {
            str(binding.get("channel", ""))
            for operation in self.plan.get("operation_metadata", {}).get(
                "operations", []
            )
            if isinstance(operation, Mapping)
            for binding in [
                *operation.get("inputs", []),
                *operation.get("outputs", []),
            ]
            if isinstance(binding, Mapping)
        }
        pending = {
            channel: values
            for channel, values in self.protocol_adapter.snapshot().items()
            if channel in operation_channels and values
        }
        if pending:
            raise CoverageRuntimeError(
                "runtime.operation_finalization: finite test ended with accepted "
                f"operation transfers lacking a checked job disposition: {pending!r}"
            )

        self.operation_monitor.reset()
        self.protocol_adapter.reset()
        self.protocol_coverage_monitor.reset()
        self.lifecycle_coverage_monitor.reset()
        self._previous_values.clear()
        self._error_seen.clear()

    def _hit(self, obligation_id: str, bin_name: str) -> None:
        self.coverage_model.sample_bin(obligation_id, bin_name)

    def _sample_protocol_failure_diagnostics(
        self,
        snapshot: ContractSnapshot,
        obligation_ids: set[str] | frozenset[str] | None = None,
    ) -> None:
        """Record diagnostic-only protocol bins for an assertion-failing edge.

        Required coverage describes legal behavior and is never credited from
        an illegal edge. Explicitly optional bins may classify the violation
        itself, such as an AXI burst that would cross a 4-KiB boundary. Sample
        the monitor transactionally so the failing edge cannot advance later
        temporal coverage state.
        """

        saved_state = deepcopy(self.protocol_coverage_monitor.state)
        saved_cycle = self.protocol_coverage_monitor.cycle
        try:
            hits = self.protocol_coverage_monitor.sample(snapshot, obligation_ids)
        except ValueError:
            return
        finally:
            self.protocol_coverage_monitor.state = saved_state
            self.protocol_coverage_monitor.cycle = saved_cycle

        for obligation_id, bin_name in hits:
            obligation = self.obligations.get(obligation_id, {})
            diagnostic_bins = {
                str(spec.get("name", ""))
                for spec in obligation.get("bins", [])
                if isinstance(spec, Mapping) and spec.get("required", True) is False
            }
            if bin_name in diagnostic_bins:
                self._hit(obligation_id, bin_name)

    @staticmethod
    def _signal(snapshot: ContractSnapshot, name: str) -> int:
        if name not in snapshot:
            raise CoverageRuntimeError(
                f"Coverage plan references signal {name!r} absent from the TB snapshot"
            )
        return int(snapshot[name])

    @staticmethod
    def _signal_width(snapshot: ContractSnapshot, name: str, declared_width: Any = 0) -> int:
        """Resolve a signal width without interpreting SystemVerilog expressions.

        Contracts intentionally preserve parameterized widths such as
        ``$clog2(FIR_TAPS)``.  At simulation time the elaborated DUT handle is the
        authority for the concrete width; a literal contract width is only a
        fallback for lightweight unit-test handles that do not implement len().
        """

        if name not in snapshot:
            raise CoverageRuntimeError(
                f"Coverage plan references signal {name!r} absent from the TB snapshot"
            )
        width = int(snapshot.widths.get(name, 0))
        if isinstance(width, int) and width > 0:
            return width
        if isinstance(declared_width, int) and not isinstance(declared_width, bool):
            return max(0, declared_width)
        if isinstance(declared_width, str) and declared_width.strip().isdigit():
            return int(declared_width.strip())
        return 0

    def sample_snapshot(
        self,
        snapshot: ContractSnapshot,
        protocol_assertions: Callable[[Mapping[str, int]], Mapping[str, int]] | None,
        *,
        protocol_obligation_ids: Sequence[str] | None = None,
        sample_shared_domains: bool = True,
        clock_name: str | None = None,
    ) -> None:
        """Sample one clock domain from an immutable TB-captured observation.

        ``protocol_obligation_ids`` partitions protocol state for multi-clock
        interfaces. ``sample_shared_domains`` is true only for the primary clock,
        which owns lifecycle and operation sampling.
        """

        selected_protocol_ids = (
            None
            if protocol_obligation_ids is None
            else frozenset(map(str, protocol_obligation_ids))
        )

        self.samples += 1
        self._last_snapshot = snapshot
        self._recent_snapshots.append(
            {"sample": self.samples, "signals": _evidence_snapshot(snapshot)}
        )
        if protocol_assertions is None and any(
            item.get("template") == "stall_stability"
            and (
                selected_protocol_ids is None
                or identity in selected_protocol_ids
            )
            for identity, item in self.obligations.items()
        ):
            raise CoverageRuntimeError(
                "TB did not provide its contract-generated protocol assertion function"
            )
        completed_stalls: Mapping[str, int] = {}
        if protocol_assertions is not None:
            try:
                completed_stalls = protocol_assertions(snapshot) or {}
            except AssertionError as exc:
                if not self._reset_is_active(snapshot):
                    self._sample_protocol_failure_diagnostics(
                        snapshot, selected_protocol_ids
                    )
                self._assertion_failure(
                    "tb.contract_generated_protocol", str(exc), snapshot=snapshot
                )
            if not isinstance(completed_stalls, Mapping):
                raise CoverageRuntimeError(
                    "TB protocol assertion callback must return completed stall lengths"
                )
        reset_active = self._reset_is_active(snapshot)
        if sample_shared_domains and reset_active and not self._reset_active_previous:
            self.reset_epoch += 1
        if sample_shared_domains:
            self._reset_active_previous = reset_active
        self.observation_adapters.observe(snapshot, event_sequence=self.samples,
            reset_epoch=self.reset_epoch, reset_active=reset_active, clock_name=clock_name)
        if sample_shared_domains:
            try:
                for obligation_id, bin_name in self.lifecycle_coverage_monitor.sample(
                    snapshot, reset_active=reset_active
                ):
                    self._hit(obligation_id, bin_name)
            except ValueError as exc:
                self._assertion_failure(
                    "runtime.lifecycle_coverage_sampling", str(exc), snapshot=snapshot
                )
        if reset_active:
            # Ready/valid assertions are conventionally disabled during reset.
            # The frozen reset contract may abort an in-flight transaction, so a
            # source is allowed to withdraw valid and payload without completing
            # the pre-reset handshake.
            if sample_shared_domains:
                self.protocol_adapter.reset()
            self.protocol_coverage_monitor.reset()
        elif sample_shared_domains:
            self.protocol_adapter.observe(
                snapshot,
                event_sequence=self.samples,
                reset_epoch=self.reset_epoch,
            )
        completed_by_channel = {
            (
                str(self.obligations[obligation_id]["bindings"]["valid"]),
                str(self.obligations[obligation_id]["bindings"]["ready"]),
            ): int(length)
            for obligation_id, length in completed_stalls.items()
            if obligation_id in self.obligations
            and self.obligations[obligation_id].get("template") == "stall_stability"
            and self.obligations[obligation_id].get("bindings", {}).get("valid")
            and self.obligations[obligation_id].get("bindings", {}).get("ready")
        }
        for obligation_id, obligation in self.obligations.items():
            if selected_protocol_ids is not None:
                if obligation_id.startswith("protocol_transaction."):
                    if obligation_id not in selected_protocol_ids:
                        continue
                elif not sample_shared_domains:
                    continue
            template = str(obligation["template"])
            bindings = obligation.get("bindings", {})
            if reset_active and template in {"handshake_states", "stall_stability"}:
                continue
            if template == "handshake_states":
                valid_expression = bindings.get("valid_expression")
                ready_expression = bindings.get("ready_expression")
                valid = int(
                    evaluate_protocol_expression(valid_expression, snapshot)
                    if isinstance(valid_expression, Mapping)
                    else bool(self._signal(snapshot, str(bindings["valid"])))
                )
                ready = int(
                    evaluate_protocol_expression(ready_expression, snapshot)
                    if isinstance(ready_expression, Mapping)
                    else bool(self._signal(snapshot, str(bindings["ready"])))
                )
                self.coverage_model.sample_handshake(obligation_id, valid, ready)
            elif template == "stall_stability":
                if obligation_id in completed_stalls:
                    length = int(completed_stalls[obligation_id])
                    if length <= 0:
                        raise CoverageRuntimeError(
                            f"Invalid completed stall length for {obligation_id}: {length}"
                        )
                    self._stall_observations.setdefault(obligation_id, []).append(length)
                    self.coverage_model.sample_stall_length(obligation_id, length)
            elif template == "reset_behavior":
                self._sample_reset(snapshot, obligation_id, bindings)
            elif template == "completion_behavior":
                self._sample_completion(snapshot, obligation_id, bindings)
            elif template == "error_behavior":
                self._sample_error(snapshot, obligation_id, bindings)
            elif template == "address_alignment" and not reset_active:
                self._sample_address(snapshot, obligation_id, bindings)
        if not reset_active:
            try:
                for obligation_id, bin_name in self.protocol_coverage_monitor.sample(
                    snapshot, selected_protocol_ids
                ):
                    self._hit(obligation_id, bin_name)
            except ValueError as exc:
                self._assertion_failure(
                    "runtime.protocol_coverage_sampling", str(exc), snapshot=snapshot
                )
        if sample_shared_domains:
            try:
                self.operation_monitor.sample(
                    snapshot,
                    self.coverage_model.sample_operation,
                    reset_active=reset_active,
                    completed_stalls=completed_by_channel,
                )
            except OperationSamplingError as exc:
                self._assertion_failure("runtime.operation_sampling", str(exc), snapshot=snapshot)

    def observe_reset_snapshot(
        self,
        snapshot: ContractSnapshot,
        protocol_assertions: Callable[[Mapping[str, int]], Mapping[str, int]] | None,
    ) -> None:
        """Do not miss a legal synchronous reset pulse between half-cycle samples.

        Only reset input is read here, not post-edge output data. Ordinary stall
        checking stays in the generated TB's pre-active-edge sampling coroutine.
        """
        if not self._reset_is_active(snapshot):
            return
        if not self._reset_active_previous:
            self.reset_epoch += 1
        self._reset_active_previous = True
        if protocol_assertions is not None:
            try:
                protocol_assertions(snapshot)
            except AssertionError as exc:
                self._assertion_failure(
                    "tb.contract_generated_protocol", str(exc), snapshot=snapshot
                )
        self.operation_monitor.reset(preserve_reset_observers=True)
        self.protocol_adapter.reset()
        self.protocol_coverage_monitor.reset()
        try:
            for obligation_id, bin_name in self.lifecycle_coverage_monitor.sample(
                snapshot, reset_active=True
            ):
                self._hit(obligation_id, bin_name)
        except ValueError as exc:
            self._assertion_failure(
                "runtime.lifecycle_coverage_sampling", str(exc), snapshot=snapshot
            )
        for obligation_id, obligation in self.obligations.items():
            if obligation.get("template") == "reset_behavior":
                self._sample_reset(snapshot, obligation_id, obligation["bindings"])

    def _reset_is_active(self, snapshot: ContractSnapshot) -> bool:
        for obligation in self.obligations.values():
            if obligation.get("template") != "reset_behavior":
                continue
            bindings = obligation.get("bindings", {})
            active_value = bindings.get("active_value")
            if active_value not in {0, 1}:
                continue
            signal = str(bindings.get("signal", ""))
            return int(bool(self._signal(snapshot, signal))) == int(active_value)
        return False

    def sample_operation(
        self,
        operation_name: str,
        fields: Mapping[str, Any],
        stimulus_kind: str,
        stimulus_id: str | None = None,
    ) -> None:
        """Associate a checked job and sample code-owned canonical classifiers.

        Caller-supplied ``fields`` never hit bins.  Known-family values come only
        from verifier_tool evidence computed inside the generated checked-stimulus
        wrapper; unknown features continue to use clock-observed bindings.
        """

        if stimulus_kind not in {"directed", "randomized"}:
            raise CoverageRuntimeError(
                "sample_operation stimulus_kind must be directed or randomized"
            )
        stimulus_record: dict[str, Any] | None = None
        if stimulus_id is not None:
            stimulus_record = self._stimulus_by_id.get(str(stimulus_id))
            if stimulus_record is None:
                raise CoverageRuntimeError(
                    f"sample_operation references unknown stimulus_id {stimulus_id!r}"
                )
            if stimulus_record["kind"] != stimulus_kind:
                raise CoverageRuntimeError(
                    "sample_operation stimulus_kind must match its recorded stimulus"
                )

        matched = any(point["bindings"]["operation_name"] == operation_name
                      for point in self.operation_monitor.points.values())
        matched_bins: list[str] = []
        if not matched:
            raise CoverageRuntimeError(
                f"No operation coverage is registered for {operation_name!r}"
            )
        before_hits = self._bin_hit_counts()
        if stimulus_record is not None:
            if any(
                item.get("operation_name") == operation_name
                for item in stimulus_record.get("operation_samples", [])
            ):
                return
            evidence = stimulus_record.get("operation_evidence", {}).get(
                operation_name, {}
            )
            if isinstance(evidence, Mapping):
                for identity, point in self.operation_monitor.points.items():
                    bindings = point["bindings"]
                    sampling = bindings.get("sampling", {})
                    if (
                        bindings.get("operation_name") != operation_name
                        or sampling.get("template") != "canonical_job"
                    ):
                        continue
                    concept = str(bindings.get("concept", ""))
                    values = evidence.get(concept, [])
                    if not isinstance(values, list):
                        raise CoverageRuntimeError(
                            f"Canonical evidence for {operation_name}.{concept} must be a list"
                        )
                    for value in values:
                        self.coverage_model.sample_operation(identity, value)
                        self.operation_monitor.counts[identity] = (
                            self.operation_monitor.counts.get(identity, 0) + 1
                        )
                        self.operation_monitor.last_values[identity] = value
        after_hits = self._bin_hit_counts()
        matched_bins = sorted(
            bin_id
            for bin_id, count in after_hits.items()
            if count > before_hits.get(bin_id, 0)
        )
        self.operation_samples += 1
        if stimulus_kind == "randomized":
            self.randomized_operation_samples += 1
        else:
            self.directed_operation_samples += 1
        if stimulus_record is not None:
            stimulus_record["operation_samples"].append(
                {
                    "operation_name": operation_name,
                    "fields": {},
                    "ignored_runtime_fields": sorted(fields),
                    "matched_bins": sorted(set(matched_bins)),
                    "runtime_sampled_points": sorted(
                        identity for identity, point in self.operation_monitor.points.items()
                        if point["bindings"]["operation_name"] == operation_name
                    ),
                }
            )
            stimulus_record["covered_bins"] = sorted(
                set(stimulus_record["covered_bins"]) | set(matched_bins)
            )
            self._bin_hits_at_last_stimulus = self._bin_hit_counts()
            self.write_stimulus_ledger()

    def sample_extension_coverage(
        self, request_id: str, hits: Sequence[str] | set[str]
    ) -> tuple[str, ...]:
        """Credit extension bins classified from simulator-derived evidence.

        The extension classifier decides which named bins the observed evidence
        satisfies.  This trusted boundary only accepts names declared by the
        validated extension plan and samples them into the shared denominator.
        """

        if isinstance(hits, (str, bytes)) or not isinstance(hits, (list, tuple, set)):
            raise CoverageRuntimeError(
                "extension coverage hits must be a list, tuple, or set of bin names"
            )
        identity = str(request_id).strip()
        # A request ID can also be an operation coverpoint ID. It only names
        # an extension directly when the resolved obligation has that template.
        obligation_id = identity
        obligation = self.obligations.get(obligation_id, {})
        if obligation.get("template") != "extension_coverpoint":
            obligation_id = f"extension.{identity}"
            obligation = self.obligations.get(obligation_id, {})
        if obligation.get("template") != "extension_coverpoint":
            raise CoverageRuntimeError(
                f"No required extension coverage obligation for {request_id!r}"
            )
        names = tuple(dict.fromkeys(map(str, hits)))
        declared = {
            str(item.get("name", "")) for item in obligation.get("bins", [])
        }
        unknown = sorted(set(names) - declared)
        if unknown:
            raise CoverageRuntimeError(
                f"Extension {request_id!r} reported undeclared coverage bin(s) {unknown}"
            )
        for name in names:
            self.coverage_model.sample_bin(obligation_id, name)
        return names

    def record_stimulus(
        self,
        stimulus_kind: str,
        stimulus: Mapping[str, Any],
        expected: Mapping[str, Any],
        label: str | None = None,
        operation_evidence: Mapping[str, Any] | None = None,
        operation_metadata: Mapping[str, Any] | None = None,
        operations: tuple[str, ...] | list[str] = (),
        observed: Mapping[str, Any] | None = None,
    ) -> str:
        """Persist one real DUT job after its independent oracle check succeeds.

        Generated tests call this after the DUT output has matched ``expected``.
        Operation samples for a composed job then reference the returned ID.
        """

        if stimulus_kind not in {"directed", "randomized"}:
            raise CoverageRuntimeError(
                "record_stimulus stimulus_kind must be directed or randomized"
            )
        if (stimulus_kind == "randomized"
                and self.plan.get("requirements", {}).get("randomized_stimulus_enabled") is False):
            raise CoverageRuntimeError("Randomized stimulus is disabled by this run's verification policy")
        if not isinstance(stimulus, Mapping) or not isinstance(expected, Mapping):
            raise CoverageRuntimeError(
                "record_stimulus stimulus and expected must be mappings"
            )
        stimulus_value = _json_value(stimulus, "stimulus")
        expected_value = _json_value(expected, "expected")
        observed_value = _json_value(
            observed if observed is not None else expected,
            "observed",
        )
        captured_channels = self.protocol_adapter.snapshot()
        captured_events = self.protocol_adapter.event_snapshot()
        self.observation_adapters.pending.clear()
        pending_command_events: dict[str, list[dict[str, Any]]] = {}
        external_assertion_checks: dict[str, list[str]] = {}
        if operation_metadata is not None and operations:
            metadata_by_name = {
                str(item.get("operation_name")): item
                for item in operation_metadata.get("operations", [])
                if isinstance(item, Mapping)
            }
            accepted_stimulus: dict[str, Any] = {}
            accepted_outputs: dict[str, Any] = {}
            for operation_name in map(str, operations):
                item = metadata_by_name.get(operation_name)
                if item is not None:
                    accepted_stimulus.update(
                        self._consume_observed_objects(item, 'input', stimulus_value)
                    )
                    accepted_outputs.update(
                        self._consume_observed_objects(item, 'output')
                    )
            planned_evidence = classify_checked_operations(
                operation_metadata,
                list(map(str, operations)),
                stimulus_value,
                expected_value,
                observed_value,
            )
            if (
                self.protocol_adapter.channels
                and planned_evidence
                and not accepted_stimulus
            ):
                raise CoverageRuntimeError(
                    "A functional job reached the golden checker, but the code-owned "
                    "protocol adapter captured no accepted input transfers"
                )
            if self.protocol_adapter.channels and planned_evidence and not accepted_outputs:
                raise CoverageRuntimeError(
                    "A functional job reached the golden checker, but the code-owned "
                    "protocol adapter captured no accepted output transfers"
                )
            classifier_stimulus = accepted_stimulus or stimulus_value
            for operation_name in map(str, operations):
                item = metadata_by_name.get(operation_name)
                if item is None or not accepted_stimulus:
                    continue
                command_channels = item.get("lifecycle", {}).get(
                    "job_accept_channels", []
                )
                if command_channels:
                    accepted_commands = [
                        event
                        for command in command_channels
                        for event in command_events_for_attribution(
                            command, captured_events.get(str(command.get("channel", "")), []),
                        )
                    ]
                    # A legal next command can handshake immediately after
                    # result retirement, before the Python recorder observes the
                    # completion pulse. Associate the retiring job by the real
                    # output-transfer event boundary, not by reset epoch alone.
                    # Do not trim operand/result events: extra data must still fail.
                    outputs = list(item.get("outputs", []))
                    if len(accepted_commands) > 1 and outputs and all(
                        output.get("protocol_profile") == "ready_valid"
                        for output in outputs
                    ):
                        output_events = [event for output in outputs for event in captured_events.get(str(output.get("channel", "")), [])]
                        if output_events:
                            retirement = max(int(event["acceptance_event_sequence"]) for event in output_events)
                            for command in command_channels:
                                channel = str(command.get("channel", ""))
                                events = captured_events.get(channel, [])
                                future = [event for event in events if int(event["acceptance_event_sequence"]) > retirement]
                                if future:
                                    pending_command_events[channel] = future
                                    captured_events[channel] = [event for event in events if int(event["acceptance_event_sequence"]) <= retirement]
                                    captured_channels[channel] = [int(event["value"]) for event in captured_events[channel] if "value" in event]
                            accepted_commands = [event for event in accepted_commands if int(event["acceptance_event_sequence"]) <= retirement]
                    if len(accepted_commands) != 1:
                        raise CoverageRuntimeError(
                            f"checked job {operation_name} needs exactly one role-bound "
                            f"accepted command in its reset epoch, found {len(accepted_commands)}"
                        )
                    if int(accepted_commands[0]["reset_epoch"]) != self.reset_epoch:
                        raise CoverageRuntimeError(
                            f"checked job {operation_name} command belongs to a stale reset epoch"
                        )
                planned_job = assemble_canonical_job(
                    item, stimulus_value, expected_value, observed_value
                )
                accepted_job = assemble_canonical_job(
                    item, accepted_stimulus, expected_value, observed_value
                )
                if (
                    planned_job is not None
                    and accepted_job is not None
                    and planned_job.inputs != accepted_job.inputs
                ):
                    from multigent.verifier_tool.operation.assertion.comparison import logical_integer_values
                    sizes = {str(binding['data_object']): {
                        'declared_scalars': len(logical_integer_values(stimulus_value.get(str(binding['data_object']), []))),
                        'captured_scalars': len(accepted_stimulus.get(str(binding['data_object']), []))}
                        for binding in item.get('inputs', [])}
                    raise CoverageRuntimeError(
                        f"TB stimulus differs from role-bound accepted transfers for {operation_name}; input_counts={sizes}. "
                        "A checked-stimulus record consumes one complete frozen job and all captured evidence since its boundary. "
                        "Record each awaited job before sending the next; do not submit one frame against a whole buffered batch or "
                        "reuse consumed results. If batching is part of the frozen operation, represent its complete declared shape."
                    )
                if item.get('arithmetic', {}).get('classifier_profile') == 'llm_extension':
                    # The frozen contract delegates arithmetic/serialization to
                    # explicit generated implementations, not the catalog model.
                    # Still independently bind ALL inputs/outputs to real events.
                    from multigent.verifier_tool.operation.assertion.comparison import (
                        logical_integer_values, operation_outputs_match,
                    )
                    for binding in item.get('inputs', []):
                        name = str(binding['data_object'])
                        if name not in stimulus_value or name not in accepted_stimulus:
                            raise CoverageRuntimeError(
                                f'Missing accepted input object {name!r}; operation={operation_name!r}; '
                                f'provided_objects={sorted(stimulus_value)}; captured_objects={sorted(accepted_stimulus)}. '
                                'Operation checked-stimulus records require actual decoded operands and expected/observed output mappings, '
                                'including after reset recovery. A scenario name or extension_ok Boolean is not operation data. '
                                'Keep protocol/lifecycle event coverage separate; if recording a recovery computation, supply its real operands and result.')
                        if logical_integer_values(stimulus_value[name]) != accepted_stimulus[name]:
                            raise CoverageRuntimeError(f'TB stimulus differs from captured decoded inputs for {operation_name}.{name}')
                    wanted, supplied, captured = {}, {}, {}
                    for binding in item.get('outputs', []):
                        name = str(binding['data_object'])
                        if name not in expected_value or name not in observed_value or name not in accepted_outputs:
                            raise CoverageRuntimeError(f'Missing checked output object {name!r}')
                        wanted[name] = logical_integer_values(expected_value[name])
                        supplied[name] = logical_integer_values(observed_value[name])
                        captured[name] = accepted_outputs[name]
                    if supplied != captured:
                        raise CoverageRuntimeError(f'TB observed mapping differs from captured decoded outputs for {operation_name}')
                    if not operation_outputs_match(operation_metadata, [operation_name], wanted, captured):
                        raise CoverageRuntimeError(f'Captured decoded outputs differ from the independent golden for {operation_name}')
                    external_assertion_checks[operation_name] = [
                        'captured_extension_inputs_match_stimulus',
                        'captured_extension_outputs_match_observed',
                        'contract_numeric_comparison',
                    ]
                else:
                    from multigent.verifier_tool.operation.assertion.external import assert_external_operation_invariants
                    external_assertion_checks[operation_name] = list(
                        assert_external_operation_invariants(item, accepted_stimulus, accepted_outputs)
                    )
                    trusted_expected = evaluate_canonical_operation(item, accepted_stimulus)
                    selected_expected = {
                        str(binding["data_object"]): expected_value.get(
                            str(binding["data_object"])
                        )
                        for binding in item.get("outputs", [])
                    }
                    selected_observed = {
                        str(binding["data_object"]): observed_value.get(
                            str(binding["data_object"])
                        )
                        for binding in item.get("outputs", [])
                    }
                    selected_accepted = {
                        str(binding["data_object"]): accepted_outputs.get(
                            str(binding["data_object"])
                        )
                        for binding in item.get("outputs", [])
                    }
                    if selected_expected != trusted_expected:
                        raise CoverageRuntimeError(
                            f"TB expected values differ from the code-owned numeric profile for {operation_name}; "
                            f"trusted={trusted_expected!r}, supplied={selected_expected!r}"
                        )
                    from multigent.verifier_tool.operation.assertion.comparison import operation_outputs_match
                    if not operation_outputs_match(operation_metadata, [operation_name], trusted_expected, selected_accepted):
                        raise CoverageRuntimeError(
                            f"role-bound accepted DUT outputs differ from the code-owned numeric profile for {operation_name}; "
                            f"trusted={trusted_expected!r}, accepted={selected_accepted!r}"
                        )
                    if selected_observed != selected_accepted:
                        raise CoverageRuntimeError(
                            f"TB observed mapping is not the role-bound accepted DUT output for {operation_name}; "
                            f"supplied={selected_observed!r}, accepted={selected_accepted!r}"
                        )
                for binding in item.get("outputs", []):
                    channel_name = str(binding.get("channel", ""))
                    channel_events = captured_events.get(channel_name, [])
                    # AXI4 WLAST terminates each write burst, not the whole
                    # logical output tensor. Its AWLEN/WLAST relation is owned
                    # by the AXI protocol checker. Apply this logical-output
                    # framing rule only to a direct ready/valid result stream.
                    if (
                        binding.get("protocol_profile") != "ready_valid"
                        or "last" not in binding.get("signals", {})
                    ):
                        continue
                    last_values = [int(event.get("last", 0)) for event in channel_events]
                    if not last_values or any(last_values[:-1]) or last_values[-1] != 1:
                        raise CoverageRuntimeError(
                            f"role-bound output framing for {operation_name}.{channel_name} "
                            "must assert LAST only on the final accepted logical output; "
                            f"accepted_last={last_values!r}"
                        )
                for obligation_id, bin_name in self.lifecycle_coverage_monitor.record_checked_job(
                    operation_name
                ):
                    self._hit(obligation_id, bin_name)
                completion_signals = set(
                    map(
                        str,
                        item.get("lifecycle", {})
                        .get("status_bindings", {})
                        .get("completion", []),
                    )
                )
                completion_ids = [
                    obligation_id
                    for obligation_id, obligation in self.obligations.items()
                    if obligation.get("template") == "completion_behavior"
                    and str(obligation.get("bindings", {}).get("signal", ""))
                    in completion_signals
                ]
                if completion_signals and completion_ids:
                    completion_count = sum(
                        self._completion_events.get(identity, 0)
                        for identity in completion_ids
                    )
                    if completion_count != self._completion_count_at_last_record + 1:
                        raise CoverageRuntimeError(
                            f"checked job {operation_name} needs exactly one new role-bound "
                            "completion event after the previous disposition; "
                            f"previous={self._completion_count_at_last_record}, current={completion_count}"
                        )
                    self._completion_count_at_last_record = completion_count
            operation_evidence = classify_checked_operations(
                operation_metadata,
                list(map(str, operations)),
                classifier_stimulus,
                expected_value,
                observed_value,
            )
        evidence_value = _json_value(operation_evidence or {}, "operation_evidence")
        self._stimulus_sequence += 1
        safe_test_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", self._current_test)
        stimulus_id = f"{safe_test_name}:{self._stimulus_sequence:06d}"
        current_hits = self._bin_hit_counts()
        newly_covered = sorted(
            bin_id
            for bin_id, count in current_hits.items()
            if count > 0 and self._bin_hits_at_last_stimulus.get(bin_id, 0) == 0
        )
        digest_source = {
            "kind": stimulus_kind,
            "stimulus": stimulus_value,
            "expected": expected_value,
            "operation_evidence": evidence_value,
            "accepted_channel_payloads": captured_channels,
            "accepted_channel_events": captured_events,
            "reset_epoch": self.reset_epoch,
        }
        record = {
            "id": stimulus_id,
            "digest": hashlib.sha256(
                json.dumps(
                    digest_source, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest(),
            "test": self._current_test,
            "kind": stimulus_kind,
            "label": None if label is None else str(label),
            "stimulus": stimulus_value,
            "expected": expected_value,
            "operation_evidence": evidence_value,
            "accepted_channel_payloads": captured_channels,
            "accepted_channel_events": captured_events,
            "reset_epoch": self.reset_epoch,
            "job_key": [self.reset_epoch, self._stimulus_sequence],
            "covered_bins": newly_covered,
            "operation_samples": [],
            "external_assertion_checks": external_assertion_checks,
            "local_observation_adapters": self.observation_adapters.evidence(),
            "component_execution": self.component_registry.report(),
        }
        self.stimulus_records.append(record)
        self._stimulus_by_id[stimulus_id] = record
        self._bin_hits_at_last_stimulus = current_hits
        if stimulus_kind == "randomized":
            self.randomized_stimuli += 1
        else:
            self.directed_stimuli += 1
        # Flush every checked job so a later simulation timeout does not erase
        # already completed stimulus evidence.
        self.write_stimulus_ledger()
        self.observation_adapters.commit()
        self.protocol_adapter.reset()
        for channel, events in pending_command_events.items():
            self.protocol_adapter.events[channel] = [dict(event) for event in events]
            self.protocol_adapter.values[channel] = [int(event["value"]) for event in events if "value" in event]
        return stimulus_id

    def _bin_hit_counts(self) -> dict[str, int]:
        hits: dict[str, int] = {}
        for obligation_id, obligation in self.obligations.items():
            detailed = self.coverage_model.detailed_coverage(obligation_id)
            for spec in obligation["bins"]:
                name = str(spec["name"])
                hits[f"{obligation_id}.{name}"] = int(detailed.get(name, 0))
        return hits

    def _sample_reset(
        self, dut: Any, obligation_id: str, bindings: Mapping[str, Any]
    ) -> None:
        signal = str(bindings["signal"])
        value = int(bool(self._signal(dut, signal)))
        active_value = bindings.get("active_value")
        if active_value not in {0, 1}:
            raise CoverageRuntimeError(
                f"Reset {signal!r} needs explicit active-high/active-low semantics"
            )
        for bin_name in reset_signal_bins(value, int(active_value), self._previous_values.get(signal)):
            self._hit(obligation_id, bin_name)
        self._previous_values[signal] = value

    def _sample_completion(
        self, dut: Any, obligation_id: str, bindings: Mapping[str, Any]
    ) -> None:
        signal = str(bindings["signal"])
        value = int(bool(self._signal(dut, signal)))
        previous = self._previous_values.get(signal, 0)
        if value and not previous:
            count = self._completion_events.get(obligation_id, 0) + 1
            self._completion_events[obligation_id] = count
            for bin_name in completion_bins(count):
                self._hit(obligation_id, bin_name)
        self._previous_values[signal] = value

    def _sample_error(
        self, dut: Any, obligation_id: str, bindings: Mapping[str, Any]
    ) -> None:
        signal = str(bindings["signal"])
        value = int(bool(self._signal(dut, signal)))
        if value:
            self._error_seen.add(obligation_id)
        for bin_name in error_signal_bins(value, obligation_id in self._error_seen):
            self._hit(obligation_id, bin_name)

    def _sample_address(
        self, dut: Any, obligation_id: str, bindings: Mapping[str, Any]
    ) -> None:
        valid_name = str(bindings.get("valid", ""))
        ready_name = str(bindings.get("ready", ""))
        if not valid_name or not ready_name:
            raise CoverageRuntimeError(
                f"{obligation_id} has no accepted-transfer binding for address coverage"
            )
        if not (
            self._signal(dut, valid_name) and self._signal(dut, ready_name)
        ):
            return
        signal = str(bindings["signal"])
        value = self._signal(dut, signal)
        width = self._signal_width(dut, signal, bindings.get("width", 0))
        for bin_name in address_alignment_bins(value, width):
            self._hit(obligation_id, bin_name)

    def _assertion_failure(
        self,
        obligation_id: str,
        detail: str,
        *,
        snapshot: ContractSnapshot | None = None,
    ) -> None:
        message = f"{obligation_id}: {detail}"
        self.assertion_failures.append(message)
        self.failure_records.append(
            {
                "test": self._current_test,
                "failure_role": "assertion",
                "failure_kind": "CHECKER_VIOLATION",
                "check": obligation_id,
                "detail": detail,
                "related_signal_names": _related_signal_names(detail, snapshot),
                "current_snapshot": _evidence_snapshot(snapshot) if snapshot else {},
                "recent_snapshots": list(self._recent_snapshots),
            }
        )
        self.write_report()
        raise CoverageRuntimeError(message)

    def record_test_exception(self, error: Exception, *, previous_records: int = 0,
                              test_source_path: str | None = None,
                              execution_roles: Mapping[str, str] | None = None,
                              apb_diagnostics: APBCompletionDiagnostics | None = None) -> None:
        """Preserve test failure evidence without deciding whether TB or RTL is wrong."""
        if isinstance(error, CoverageRuntimeError) and len(self.failure_records) > previous_records:
            return  # The code-owned check already recorded its richer evidence.
        frames = []
        current = error.__traceback__
        while current is not None:
            frames.append(current)
            current = current.tb_next
        origin = frames[-1] if frames else None
        owned = [frame for frame in frames if frame.tb_frame.f_code.co_filename == test_source_path]
        frame = owned[-1] if owned else origin
        filename = frame.tb_frame.f_code.co_filename if frame else None
        line = frame.tb_lineno if frame else None
        feature = None
        if filename and line:
            for number in range(line - 1, max(0, line - 4), -1):
                comment = linecache.getline(filename, number).strip()
                match = re.fullmatch(r"# (?:PROTOCOL|LLM-GENERATED OPERATION) ASSERTION \[([^\]]+)\]", comment)
                if match:
                    feature = match.group(1)
                    break
                if comment and not comment.startswith("#"):
                    break
        detail = f"{type(error).__name__}: {error}"
        check = feature or "runtime.test_exception"
        from .failure_reporting import exception_role, reusable_stimulus_frame, source_assertion_feature
        owned_frames = [{"function": f.tb_frame.f_code.co_name,
                         "file": f.tb_frame.f_code.co_filename, "line": f.tb_lineno}
                        for f in (owned if test_source_path else frames)]
        role = exception_role(owned_frames, execution_roles or {}, feature)
        direct_feature=(source_assertion_feature(filename,line)
                        if type(error) is AssertionError and frame is origin and owned else None)
        if direct_feature and role == "stimulus":
            # A mixed traffic coroutine may also contain an explicit expected/
            # observed assertion. Its directly failed statement is stronger
            # provenance than the enclosing function's coarse stimulus role.
            feature=direct_feature
            check=feature
            role="configuration" if feature=="verifier.configuration_precondition" else "assertion"
        if role == "unknown" and reusable_stimulus_frame([
            {"file": f.tb_frame.f_code.co_filename} for f in frames
        ]):
            role = "stimulus"
        kind = ("CHECKER_VIOLATION" if role == "assertion" and isinstance(error, AssertionError)
                else "STIMULUS_BLOCKED" if role == "stimulus" else "EXECUTION_ERROR")
        target = self.assertion_failures if kind == "CHECKER_VIOLATION" else self.execution_failures
        target.append(f"{check}: {detail}")
        timing = (apb_diagnostics.failure_evidence(frame, detail)
                  if apb_diagnostics and frame is origin and direct_feature else None)
        protocol_edges = apb_diagnostics.acceptance_evidence() if (
            apb_diagnostics and isinstance(error, AssertionError)
        ) else []
        self.failure_records.append({
            "test": self._current_test, "check": check, "detail": detail,
            "origin": "test_execution", "exception_type": type(error).__name__,
            "failure_role": role, "failure_kind": kind, "owned_frames": owned_frames,
            "direct_annotated_assertion": bool(direct_feature),
            "file": filename, "line": line,
            "function": frame.tb_frame.f_code.co_name if frame else None,
            "exception_origin": {"file": origin.tb_frame.f_code.co_filename,
                                 "line": origin.tb_lineno,
                                 "function": origin.tb_frame.f_code.co_name} if origin else None,
            "related_signal_names": [],
            "current_snapshot": _evidence_snapshot(self._last_snapshot) if self._last_snapshot else {},
            "recent_snapshots": list(self._recent_snapshots),
            **({"timing_diagnostic": timing} if timing else {}),
            **({"protocol_edge_evidence": protocol_edges} if protocol_edges else {}),
        })

    def report(self) -> dict[str, Any]:
        obligations: list[dict[str, Any]] = []
        missing: list[str] = []
        unmet_by_blocker: dict[str, list[str]] = {}
        covered: list[str] = []
        bin_hits: dict[str, int] = {}
        hit_bins = 0
        total_bins = 0
        for obligation_id, obligation in self.obligations.items():
            bin_rows = []
            detailed = self.coverage_model.detailed_coverage(obligation_id)
            for spec in obligation["bins"]:
                name = str(spec["name"])
                required = bool(spec.get("required", True))
                count = int(detailed.get(name, 0))
                bin_id = f"{obligation_id}.{name}"
                bin_hits[bin_id] = count
                if count > 0:
                    covered.append(bin_id)
                total_bins += int(required)
                hit_bins += int(required and count > 0)
                if required and count == 0:
                    missing.append(f"{obligation_id}.{name}")
                    automation = obligation.get("automation")
                    if isinstance(automation, Mapping) and automation.get("status") not in {
                        None, "code_owned",
                    }:
                        # Required by the contract but not automatable by the tool:
                        # name what blocks it so the failure points at its owner.
                        for blocker in blockers_of(automation):
                            unmet_by_blocker.setdefault(blocker, []).append(
                                f"{obligation_id}.{name}"
                            )
                bin_rows.append({"name": name, "required": required, "hits": count})
            obligations.append({"id": obligation_id, "bins": bin_rows})
        minimum_randomized = int(
            self.plan.get("requirements", {}).get(
                "randomized_transactions_minimum", 0
            )
        )
        randomized_transactions = (
            self.randomized_stimuli
            if self.stimulus_ledger_path is not None
            else self.randomized_operation_samples
        )
        if randomized_transactions < minimum_randomized:
            missing.append(
                f"runtime.randomized_transactions.minimum_{minimum_randomized}"
            )
        manifest = self.plan.get("verification_manifest", {})
        unresolved = list(manifest.get("unresolved_obligations", []))
        if unresolved:
            missing.extend(f"manifest.unresolved.{item}" for item in unresolved)
        known_operations = [
            item
            for item in self.plan.get("operation_metadata", {}).get(
                "operations", []
            )
            if isinstance(item, Mapping)
            and item.get("arithmetic", {}).get("classifier_profile")
            != "llm_extension"
        ]
        if known_operations and not self.stimulus_records:
            missing.append("runtime.checked_operation_jobs.minimum_1")
        pending_operation_channels = {
            channel: values
            for channel, values in self.protocol_adapter.snapshot().items()
            if values
        }
        # Domain state is only a roll-up of feature-level automation records; reported
        # only when some feature is blocked, so a fully code-owned run is unchanged.
        lifecycle_feature_plan = self.plan.get("lifecycle_plan", {}).get("feature_plan")
        automation_state = (
            {
                domain: state
                for domain, state in summarize_feature_automation(
                    {"lifecycle": lifecycle_feature_plan}
                ).items()
                if state["blocked"]
            }
            if isinstance(lifecycle_feature_plan, Mapping)
            else {}
        )
        five_verdicts = {
            "mathematical_correctness": (
                "FAIL" if self.assertion_failures else
                "NOT_EVALUATED" if self.execution_failures or not self.stimulus_records else "PASS"
            ),
            "protocol_correctness": (
                "FAIL" if self.assertion_failures else "NOT_EVALUATED" if self.execution_failures else "PASS"
            ),
            "transaction_completeness": (
                "PASS" if not pending_operation_channels else "INCOMPLETE"
            ),
            "scenario_coverage": "PASS" if not missing else "FAIL",
            "structural_tb_validity": "PASS" if self.samples > 0 else "FAIL",
        }
        return {
            "schema_version": 2,
            "coverage_engine": "cocotb-coverage",
            "coverage_namespace": self.coverage_namespace,
            "solver_reachability": list(self.solver_reachability),
            "coverage_model": self.coverage_model.manifest(),
            "operation_sampling": self.operation_monitor.report(),
            "component_execution": [*self._component_test_reports,
                {'test': self._current_test, **self.component_registry.report()}],
            "status": "PASS" if not missing and not self.assertion_failures and not self.execution_failures else "FAIL",
            "verdicts": five_verdicts,
            "taxonomy_version": manifest.get("taxonomy_version"),
            "verification_manifest_hash": self.plan.get(
                "verification_manifest_hash"
            ),
            "unresolved_obligations": unresolved,
            "monitor_activity": {
                "samples": self.samples,
                "last_event_sequence": self.samples,
                "reset_epoch": self.reset_epoch,
            },
            "pending_operation_channel_payloads": pending_operation_channels,
            "samples": self.samples,
            "operation_samples": self.operation_samples,
            "directed_operation_samples": self.directed_operation_samples,
            "randomized_operation_samples": self.randomized_operation_samples,
            "stimulus_count": len(self.stimulus_records),
            "directed_stimuli": self.directed_stimuli,
            "randomized_stimuli": self.randomized_stimuli,
            "randomized_transactions_observed": randomized_transactions,
            "stimulus_ledger_enabled": self.stimulus_ledger_path is not None,
            "randomized_transactions_minimum": minimum_randomized,
            "required_bins": total_bins,
            "hit_bins": hit_bins,
            "coverage_percent": 100.0 if not total_bins else 100.0 * hit_bins / total_bins,
            "missing_bins": missing,
            **(
                {"unmet_by_blocker": {key: sorted(value) for key, value in sorted(unmet_by_blocker.items())}}
                if unmet_by_blocker
                else {}
            ),
            **({"automation_state": automation_state} if automation_state else {}),
            "covered_bins": sorted(covered),
            "bin_hits": dict(sorted(bin_hits.items())),
            "assertion_failures": list(self.assertion_failures),
            "execution_failures": list(self.execution_failures),
            "failure_records": list(self.failure_records),
            "last_observed_snapshot": (
                _evidence_snapshot(self._last_snapshot)
                if self._last_snapshot is not None
                else {}
            ),
            "stall_lengths_observed": {
                obligation_id: list(lengths)
                for obligation_id, lengths in sorted(
                    self._stall_observations.items()
                )
            },
            "obligations": obligations,
        }

    def write_report(self) -> None:
        if self.report_path is None:
            return
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(
            json.dumps(self.report(), indent=2) + "\n", encoding="utf-8"
        )
        coverage_db.export_to_yaml(
            filename=str(self.report_path.with_suffix(".cocotb-coverage.yml"))
        )

    def write_stimulus_ledger(self) -> None:
        if self.stimulus_ledger_path is None:
            return
        self.stimulus_ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.stimulus_ledger_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "stimulus_count": len(self.stimulus_records),
                    "directed_stimuli": self.directed_stimuli,
                    "randomized_stimuli": self.randomized_stimuli,
                    "records": self.stimulus_records,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.write_report()
        self.write_stimulus_ledger()


_TRACKER: InterfaceCoverageTracker | None = None


def _json_value(value: Any, description: str) -> Any:
    """Return a detached JSON value or fail before producing a partial ledger."""

    if isinstance(value, Mapping):
        normalized = {str(key): _json_value(item, description) for key, item in value.items()}
    elif isinstance(value, (list, tuple)):
        normalized = [_json_value(item, description) for item in value]
    elif value is None or isinstance(value, (str, int, float, bool)):
        normalized = value
    elif hasattr(value, "tolist"):
        normalized = _json_value(value.tolist(), description)
    elif hasattr(value, "item"):
        normalized = _json_value(value.item(), description)
    else:
        raise CoverageRuntimeError(
            f"record_stimulus {description} contains non-JSON value {type(value).__name__}"
        )
    try:
        json.dumps(normalized, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CoverageRuntimeError(
            f"record_stimulus {description} is not finite JSON data: {exc}"
        ) from exc
    return normalized


def normalize_verification_value(value: Any, description: str) -> Any:
    """Return the same finite JSON form used by the stimulus evidence ledger."""

    return _json_value(value, str(description))


def get_coverage_tracker() -> InterfaceCoverageTracker:
    """Load runner-owned configuration and return the process-wide tracker."""

    global _TRACKER
    if _TRACKER is not None:
        return _TRACKER
    config_raw = os.environ.get("NPU_FUNCTIONAL_COVERAGE_CONFIG", "").strip()
    report_raw = os.environ.get("NPU_FUNCTIONAL_COVERAGE_REPORT", "").strip()
    ledger_raw = os.environ.get("NPU_STIMULUS_LEDGER_REPORT", "").strip()
    if not config_raw or not report_raw:
        raise CoverageRuntimeError(
            "Functional coverage environment was not supplied by the runner"
        )
    plan = json.loads(Path(config_raw).read_text(encoding="utf-8"))
    _TRACKER = InterfaceCoverageTracker(
        plan,
        Path(report_raw),
        Path(ledger_raw) if ledger_raw else None,
    )
    atexit.register(_TRACKER.close)
    return _TRACKER


def sample_contract_snapshot(
    snapshot: ContractSnapshot,
    protocol_assertions: Callable[[Mapping[str, int]], Mapping[str, int]],
    *,
    protocol_obligation_ids: Sequence[str] | None = None,
    sample_shared_domains: bool = True,
    clock_name: str | None = None,
) -> None:
    """Apply visible TB assertions and functional coverage to one observation."""

    if not isinstance(snapshot, ContractSnapshot):
        raise CoverageRuntimeError("sample_contract_snapshot requires ContractSnapshot")
    if not callable(protocol_assertions):
        raise CoverageRuntimeError("TB protocol assertion callback is missing")
    get_coverage_tracker().sample_snapshot(
        snapshot,
        protocol_assertions,
        protocol_obligation_ids=protocol_obligation_ids,
        sample_shared_domains=sample_shared_domains,
        clock_name=clock_name,
    )


def observe_contract_reset_snapshot(
    snapshot: ContractSnapshot,
    protocol_assertions: Callable[[Mapping[str, int]], Mapping[str, int]],
) -> None:
    """Preserve a short synchronous reset seen at the active edge."""

    if not isinstance(snapshot, ContractSnapshot):
        raise CoverageRuntimeError(
            "observe_contract_reset_snapshot requires ContractSnapshot"
        )
    get_coverage_tracker().observe_reset_snapshot(snapshot, protocol_assertions)


def sample_operation(
    operation_name: str,
    fields: Mapping[str, Any],
    stimulus_kind: str,
    stimulus_id: str | None = None,
) -> None:
    """Associate a checked operation with a stimulus record; fields never hit coverage.

    The name/signature are retained for source compatibility. New TBs pass {}.
    All coverage values come from reusable or custom DUT observers.
    """

    if not isinstance(fields, Mapping):
        raise CoverageRuntimeError("sample_operation fields must be a mapping")
    get_coverage_tracker().sample_operation(
        str(operation_name), fields, str(stimulus_kind), stimulus_id
    )


def sample_extension_coverage(
    request_id: str, hits: Sequence[str] | set[str]
) -> tuple[str, ...]:
    """Record observed extension-bin names in the shared coverage model."""

    return get_coverage_tracker().sample_extension_coverage(str(request_id), hits)


def record_stimulus(
    stimulus_kind: str,
    stimulus: Mapping[str, Any],
    expected: Mapping[str, Any],
    label: str | None = None,
    operation_evidence: Mapping[str, Any] | None = None,
    operation_metadata: Mapping[str, Any] | None = None,
    operations: tuple[str, ...] | list[str] = (),
    observed: Mapping[str, Any] | None = None,
) -> str:
    """Record a checked DUT stimulus and return its operation-coverage link ID."""

    return get_coverage_tracker().record_stimulus(
        str(stimulus_kind), stimulus, expected, label, operation_evidence,
        operation_metadata, operations, observed,
    )


def record_operation_solver_result(operation: str, point: str, bin_name: str, result: Any) -> dict[str, Any]:
    """Link a concrete solver result to an exact coverage target, never a DUT hit.

    Use OperationSolverDAG.generate(), whose ``witness`` includes legal concrete
    replay. A bare SAT assignment is retained as provisional mathematical evidence.
    Subset UNSAT/unknown/search exhaustion never becomes an unreachability proof.
    """
    from multigent.verifier_tool.operation.stimulus.solver_dag import SolverTargetResult
    from multigent.verifier_tool.operation.coverage.plan import canonical_operation_obligation_id
    if not isinstance(result, SolverTargetResult):
        raise CoverageRuntimeError('record_operation_solver_result requires a SolverTargetResult, not a claimed reachable Boolean')
    tracker = get_coverage_tracker()
    identity = canonical_operation_obligation_id(operation, point)
    obligation = next((p for p in tracker.plan.get('obligations', []) if p['id'] == identity), None)
    if obligation is None or bin_name not in {b['name'] for b in obligation.get('bins', [])}:
        raise CoverageRuntimeError(f'Unknown solver coverage target {identity}.{bin_name}')
    if result.status == 'witness':
        reachability = 'REACHABLE_WITNESS'
    elif result.status == 'unsat' and result.model_scope in {'exact', 'overapproximation'}:
        reachability = 'PROVEN_UNREACHABLE_IN_MODEL'
    else:
        reachability = 'UNRESOLVED'
    evidence = {'operation': str(operation), 'point': identity, 'bin': str(bin_name),
        'bin_id': f'{identity}.{bin_name}', 'target': result.target,
        'solver_status': result.status, 'model_scope': result.model_scope,
        'reachability': reachability, 'reason': result.reason,
        'inputs': dict(result.inputs), 'attempts': result.attempts,
        'concrete_replay_passed': result.status == 'witness', 'awards_dut_coverage': False}
    # Detached JSON payload; the caller cannot subsequently mutate saved evidence.
    saved = json.loads(json.dumps(evidence))
    tracker.solver_reachability.append(saved)
    return json.loads(json.dumps(saved))


def get_component_registry() -> LocalComponentRegistry:
    """The active test's components, installed by contract_coverage before work."""
    return get_coverage_tracker().component_registry


def contract_coverage():
    """Run the code-owned monitor visibly embedded in the generated TB."""

    def decorate(test_function):
        @functools.wraps(test_function)
        async def monitored(dut, *args, **kwargs):
            import cocotb
            from asyncio import CancelledError

            tracker = get_coverage_tracker()
            tracker.begin_test(test_function.__name__)
            try:
                tracker.bind_components(test_function.__globals__)
                tracker.operation_monitor.bind_observers(test_function.__globals__)
                tracker.protocol_adapter.bind_io_decoders(test_function.__globals__)
            except (OperationSamplingError, ProtocolAdapterError, ComponentExtensionError) as exc:
                raise CoverageRuntimeError(str(exc)) from exc
            monitor_function = test_function.__globals__.get(
                "_contract_generated_monitor"
            )
            if not callable(monitor_function):
                raise CoverageRuntimeError(
                    "Generated TB is missing _contract_generated_monitor"
                )
            declared_names = test_function.__globals__.get("CONTRACT_SIGNAL_NAMES")
            if tuple(declared_names or ()) != tracker.signal_names:
                raise CoverageRuntimeError(
                    "TB CONTRACT_SIGNAL_NAMES differs from the runner-owned contract plan"
                )
            protocol_state = test_function.__globals__.get("_CONTRACT_PROTOCOL_STATE")
            if not isinstance(protocol_state, dict):
                raise CoverageRuntimeError(
                    "Generated TB is missing _CONTRACT_PROTOCOL_STATE"
                )
            protocol_state.clear()
            monitor_task = cocotb.start_soon(monitor_function(dut))
            apb_diagnostics = APBCompletionDiagnostics(tracker.plan.get("interface_contract", {}))
            diagnostic_tasks = apb_diagnostics.start(dut)
            previous_records = len(tracker.failure_records)
            try:
                result = await test_function(dut, *args, **kwargs)
                if monitor_task.done():
                    error = monitor_task.exception()
                    if error is not None:
                        raise CoverageRuntimeError(
                            f"runtime.monitor_task_failed: {type(error).__name__}: {error}"
                        ) from error
                finalizer = test_function.__globals__.get(
                    "_finalize_contract_assertions"
                ) or test_function.__globals__.get(
                    "_finalize_contract_protocol_assertions"
                )
                if not callable(finalizer):
                    raise CoverageRuntimeError(
                        "Generated TB is missing _finalize_contract_protocol_assertions"
                    )
                try:
                    finalizer()
                except AssertionError as exc:
                    raise CoverageRuntimeError(str(exc)) from exc
                tracker.end_test()
                return result
            except CancelledError as exc:
                # A cancelled cleanup Task can replace an assertion exception
                # raised by the test body. Cocotb may otherwise report the test
                # as successful cancellation. Preserve the actual failure, and
                # fail closed even when no original failure can be recovered.
                cause = exc.__context__ or exc.__cause__
                visited = {id(exc)}
                while isinstance(cause, CancelledError) and id(cause) not in visited:
                    visited.add(id(cause))
                    cause = cause.__context__ or cause.__cause__
                failure = cause if isinstance(cause, Exception) else CoverageRuntimeError(
                    'Uncaught test cancellation is not a completed checked test; handle cancellation narrowly around cleanup awaits without suppressing body failures'
                )
                tracker.record_test_exception(failure, previous_records=previous_records,
                                              test_source_path=test_function.__code__.co_filename,
                                              execution_roles=test_function.__globals__.get("CONTRACT_EXECUTION_ROLES", {}),
                                              apb_diagnostics=apb_diagnostics)
                raise failure.with_traceback(failure.__traceback__) from None
            except Exception as exc:
                tracker.record_test_exception(exc, previous_records=previous_records,
                                              test_source_path=test_function.__code__.co_filename,
                                              execution_roles=test_function.__globals__.get("CONTRACT_EXECUTION_ROLES", {}),
                                              apb_diagnostics=apb_diagnostics)
                raise
            finally:
                monitor_task.cancel()
                for task in diagnostic_tasks:
                    task.cancel()
                protocol_state.clear()
                tracker.write_report()

        return monitored

    return decorate
