"""Frozen raw-LSB policy for logical outputs; transport/status stay exact."""
from __future__ import annotations

from typing import Any, Mapping, Sequence


def compile_output_comparison_policy(architecture: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    operations = architecture.get('operations', []) or []
    result = {}
    for operation in operations:
        if not isinstance(operation, Mapping) or not operation.get('name'):
            continue  # The architecture compiler owns malformed operation diagnostics.
        declaration = operation.get('numerical_contract')
        if declaration is None and len(operations) == 1:
            declaration = architecture.get('numerical_contract', {})
        declaration = declaration or {}
        if not isinstance(declaration, Mapping):
            raise ValueError('numerical_contract must be a mapping')
        tolerance = declaration.get('maximum_absolute_error_raw_lsb', 0)
        if type(tolerance) is not int or tolerance < 0:
            raise ValueError('maximum_absolute_error_raw_lsb must be a nonnegative integer')
        result[str(operation['name'])] = {str(name): tolerance for name in operation.get('outputs', [])}
    return result


def _logical_match(expected: Any, observed: Any, tolerance: int) -> bool:
    if type(expected) is int and type(observed) is int:
        return abs(expected-observed) <= tolerance
    if isinstance(expected, (list, tuple)) and isinstance(observed, (list, tuple)):
        return len(expected) == len(observed) and all(
            _logical_match(a, b, tolerance) for a, b in zip(expected, observed))
    # Do not apply an element tolerance to encoded wire words, status, labels,
    # floating values, bools or dictionary leaves. Such structures stay exact.
    return type(expected) is type(observed) and expected == observed


def operation_outputs_match(
    metadata: Mapping[str, Any], operations: Sequence[str],
    expected: Mapping[str, Any], observed: Mapping[str, Any],
) -> bool:
    if set(expected) != set(observed):
        return False
    tolerances = {}
    policy = metadata.get('output_comparison_policy', {})
    for operation in operations:
        for name, tolerance in policy.get(operation, {}).items():
            if type(tolerance) is not int or tolerance < 0:
                raise ValueError('Invalid frozen output comparison policy')
            if name in tolerances and tolerances[name] != tolerance:
                raise ValueError(f'Ambiguous output tolerance for shared data object {name!r}')
            tolerances[name] = tolerance
    return all(_logical_match(value, observed[name], tolerances.get(name, 0))
               for name, value in expected.items())


def logical_integer_values(value: Any) -> list[int]:
    if type(value) is int:
        return [value]
    if isinstance(value, (list, tuple)):
        return [number for item in value for number in logical_integer_values(item)]
    raise ValueError('An extension decoder/check record must contain logical integer values, not encoded words or labels')
