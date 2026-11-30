"""Connect local observation adapters to the existing checked-job ledger.

Only the code-owned monitor appends observations. Decoders see immutable public
history and frozen metadata, never planned stimulus, a golden result or the DUT.
The adapter's interpretation still needs semantic review; receipts are not proof
of a correct decoder or of physically unobservable internal behavior.
"""
from __future__ import annotations

from copy import deepcopy
from math import prod
from types import MappingProxyType
from typing import Mapping

from .local import ComponentExtensionError, LocalComponentRegistry


def immutable(value):
    if isinstance(value, Mapping):
        return MappingProxyType({key: immutable(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(immutable(item) for item in value)
    return value


class OperationObservationAdapters:
    def __init__(self, namespace, registry: LocalComponentRegistry):
        self.registry = registry
        self.bindings = {}
        self.observations = []
        self.watermarks = {}
        self.pending = {}
        metadata = namespace.get('CONTRACT_OPERATION_METADATA', {})
        objects = {(str(op['operation_name']), str(b['data_object'])): (b, direction)
                   for op in metadata.get('operations', [])
                   for direction in ('inputs', 'outputs') for b in op.get(direction, [])}
        raw = namespace.get('OPERATION_IO_ADAPTERS', [])
        if not isinstance(raw, (list, tuple)):
            raise ComponentExtensionError('OPERATION_IO_ADAPTERS must be a literal list')
        for item in raw:
            if not isinstance(item, Mapping) or set(item) - {'operation', 'data_object', 'component', 'retain_inputs'} or not {'operation', 'data_object', 'component'} <= set(item):
                raise ComponentExtensionError('I/O adapter needs operation, data_object, component and optional retain_inputs')
            if any(not isinstance(item[k], str) or not item[k] for k in ('operation', 'data_object', 'component')):
                raise ComponentExtensionError('I/O adapter identities must be nonempty strings')
            key = (item['operation'], item['data_object'])
            if key not in objects or key in self.bindings:
                raise ComponentExtensionError(f'Unknown or duplicate observation adapter target {key!r}')
            binding, direction = objects[key]
            from multigent.verifier_tool.pool.operation_metadata.io_metadata import require_supported_serialization
            custom_layout = binding.get('serialization', {}).get('kind') in {'llm_extension', 'packed_encoding'}
            try:
                require_supported_serialization(binding)
            except ValueError:
                custom_layout = True
            if (not custom_layout and binding.get('protocol_profile') in {'ready_valid', 'axi4', 'axi4_lite', 'custom_mmio'}):
                raise ComponentExtensionError(f'{key}: keep the supported code-owned capture/serialization path')
            spec = registry.specs.get(item['component'], {})
            if (spec.get('abi') != 'operation_observation_adapter_v1' or
                    spec.get('component_type') not in {'evidence_adapter', 'serialization_adapter', 'memory_adapter'}):
                raise ComponentExtensionError(f'{key}: component must be a local observation adapter with operation_observation_adapter_v1 ABI')
            retain = item.get('retain_inputs', False)
            if type(retain) is not bool or (retain and direction != 'inputs'):
                raise ComponentExtensionError('retain_inputs is a Boolean for contract-persistent inputs only; outputs must be fresh')
            self.bindings[key] = dict(item)

    def observe(self, snapshot, *, event_sequence, reset_epoch, reset_active, clock_name=None):
        if self.bindings:
            self.observations.append(immutable(dict(sample_index=len(self.observations),
                event_sequence=event_sequence, reset_epoch=reset_epoch,
                reset_active=bool(reset_active), clock_name=clock_name, signals=dict(snapshot))))

    def handles(self, operation, binding):
        return (str(operation['operation_name']), str(binding['data_object'])) in self.bindings

    def decode(self, operation, binding, *, direction):
        from multigent.verifier_tool.operation.assertion.comparison import logical_integer_values
        key = (str(operation['operation_name']), str(binding['data_object']))
        declaration = self.bindings[key]
        lower = -1 if direction == 'input' and declaration.get('retain_inputs') else self.watermarks.get(key, -1)
        observations = tuple(row for row in self.observations if row['sample_index'] > lower)
        if self.observations and not (direction == 'input' and declaration.get('retain_inputs')):
            epoch = self.observations[-1]['reset_epoch']
            observations = tuple(row for row in observations if row['reset_epoch'] == epoch)
        if not observations:
            raise ComponentExtensionError(f'{key}: no fresh code-owned public observations; a planned input is not evidence')
        result = self.registry.call(declaration['component'], observations=observations,
            binding=immutable(deepcopy(binding)), dimensions=immutable(deepcopy(operation.get('dimensions', {}))))
        if not isinstance(result, Mapping) or set(result) != {'values', 'sample_indices'}:
            raise ComponentExtensionError(f'{key}: observation adapter must return exactly values and sample_indices')
        values = logical_integer_values(result['values'])
        indices = result['sample_indices']
        available = {row['sample_index'] for row in observations}
        if (not isinstance(indices, (list, tuple)) or not indices or
                any(type(i) is not int or i not in available for i in indices) or
                list(indices) != sorted(set(indices))):
            raise ComponentExtensionError(f'{key}: sample_indices must identify distinct ordered available public samples')
        dimensions = operation.get('dimensions', {})
        axes = binding.get('dimensions', [])
        if any(type(dimensions.get(axis)) is not int or dimensions[axis] <= 0 for axis in axes):
            raise ComponentExtensionError(f'{key}: missing positive frozen dimension extent')
        expected = prod(dimensions[axis] for axis in axes)
        if len(values) != expected:
            raise ComponentExtensionError(f'{key}: decoded {len(values)} logical values, frozen dimensions require {expected}; padding/extra/missing data cannot be silently accepted')
        dtype = binding.get('data_type', {})
        width = dtype.get('width_bits')
        if type(width) is int and width > 0:
            signed = bool(dtype.get('signed'))
            low, high = (-(1 << (width-1)), (1 << (width-1))-1) if signed else (0, (1 << width)-1)
            if any(not low <= value <= high for value in values):
                raise ComponentExtensionError(f'{key}: decoded values exceed the frozen data type')
        selected_indices = set(indices)
        self.pending[key] = dict(operation=key[0], data_object=key[1], direction=direction,
            component=declaration['component'], sample_indices=list(indices),
            retained_input_history=bool(declaration.get('retain_inputs')),
            source_samples=[{**{name: value for name, value in row.items() if name != 'signals'},
                'signals': {name: value if int(value).bit_length() <= 128 else hex(value)
                            for name, value in row['signals'].items()}}
                for row in observations if row['sample_index'] in selected_indices],
            interpretation='LLM-owned; not independently semantically qualified')
        return values

    def evidence(self):
        return deepcopy(list(self.pending.values()))

    def commit(self):
        for key, record in self.pending.items():
            self.watermarks[key] = max(self.watermarks.get(key, -1), max(record['sample_indices']))
        self.pending.clear()


def render_observation_adapter_guidance():
    return '''CUSTOM PUBLIC-OBSERVATION TO LEDGER ADAPTER
If the existing capture path cannot represent a frozen transport/layout, write
only the missing adapter and keep the existing driver, monitor, golden,
assertions and coverage. This is supported, not a reason to rebuild the tool.
VERIFIER_COMPONENTS = [{"id": "local.decode_native", "component_type": "evidence_adapter",
 "abi": "operation_observation_adapter_v1", "symbol": "decode_native", "dependencies": {}}]
OPERATION_IO_ADAPTERS = [{"operation": "<exact operation>",
 "data_object": "<exact object>", "component": "local.decode_native"}]
def decode_native(observations, binding, dimensions):
    ... # return {"values": logical_integer_values, "sample_indices": source_indices}
The code-owned monitor records immutable observations including reset-time
memory writes. Each record has sample_index, event_sequence, reset_epoch,
reset_active, clock_name and signals (exact frozen public ports). Select real
transfer/write/result samples and decode contract-defined order/packing/framing.
No planned inputs, golden outputs, DUT/tracker handle or expected-matching
window search is supplied or permitted as the basis for sample selection.
Return actual source sample_indices, ordered/distinct/in-range, and exactly the
logical element count implied by binding.dimensions. Data types, numeric
comparison and provenance checks remain active. A source sample may contain
several packed values. Invalid/missing observations must raise, never invent
values or guess unobservable row/job identity. Import a helper's decoder into
the owning test module. The normal checked-stimulus recorder automatically
consumes this adapter alongside builtins for all unmodified objects. Record
actual decoded logical inputs/outputs, and independently compute the golden.
After a checked job, samples cannot silently donate the same result again.
retain_inputs=True is available only for inputs whose frozen memory contents
persist across jobs; it never permits stale outputs. History is test-local.
Binding/receipt validation is not proof of decoder semantics or full coverage;
unobservable results remain explicit gaps. OPERATION_IO_DECODERS still handles
ready/valid event decoding, but OPERATION_IO_ADAPTERS supports public-trace
transports without fabricating ready/valid channels.
Observations, each row and row["signals"] are immutable Mapping objects, NOT
necessarily dict; observations and nested lists are tuples. Use indexing/get or
isinstance(x, collections.abc.Mapping), never reject a valid row with
isinstance(x, dict). Copy only when a private mutable work buffer is needed.
For native registered/cyclic outputs, derive the read address/latency/phase from
the frozen public control timeline. Never rotate or search output data to match
the golden: equal values cannot establish sample identity. If no public control
relation fixes identity, report an observation/specification gap instead of
inventing a ready/valid handshake or claiming numerical PASS.'''
