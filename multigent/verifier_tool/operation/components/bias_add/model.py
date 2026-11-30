"""Bias addition and coverage of the bias operand's legal integer domain."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Mapping

from ..._shared.primitive_profile import Operand, PrimitiveProfile
from ...errors import CanonicalOperationError
from ...integer_arithmetic import integer_bounds, wrap_integer

if TYPE_CHECKING:
    import z3


def add_bias(
    value: int, bias: int, dtype: Mapping[str, Any], conversion: str
) -> tuple[int, bool]:
    raw = value + bias
    low, high = integer_bounds(dtype)
    excursion = raw < low or raw > high
    if conversion == "wrap_twos_complement_after_add":
        return wrap_integer(raw, dtype), excursion
    if conversion == "exact":
        return raw, excursion
    raise CanonicalOperationError(f"Unsupported bias conversion {conversion!r}")


def symbolic_bias_add(
    value: z3.ArithRef,
    bias: z3.ArithRef | int,
    dtype: Mapping[str, Any],
    conversion: str,
) -> z3.ArithRef:
    """Add the supplied bias and apply the same declared integer conversion."""
    from ...symbolic_arithmetic import symbolic_wrap

    raw = value + bias
    if conversion == "wrap_twos_complement_after_add":
        return symbolic_wrap(raw, dtype)
    if conversion == "exact":
        return raw
    raise CanonicalOperationError(f"Unsupported bias conversion {conversion!r}")


_BIN_TARGETS = {
    "zero_bias": lambda low, high: 0,
    "positive_bias": lambda low, high: 1,
    "negative_bias": lambda low, high: -1,
    "minimum_bias": lambda low, high: low,
    "maximum_bias": lambda low, high: high,
}
BIN_NAMES = tuple(_BIN_TARGETS)


def coverage_targets(dtype: Mapping[str, Any]) -> dict[str, int]:
    low, high = integer_bounds(dtype)
    return {name: target(low, high) for name, target in _BIN_TARGETS.items()}


def coverage_bins(
    dtype: Mapping[str, Any], exact_bin: Callable[[str, int], dict[str, Any]]
) -> list[dict[str, Any]]:
    low, high = integer_bounds(dtype)
    bins = []
    for name, target in coverage_targets(dtype).items():
        if not low <= target <= high:
            continue
        if name == "positive_bias":
            bins.append(
                {
                    "name": name,
                    "intent": "Observe positive bias.",
                    "predicate": {"op": "between", "args": [target, high]},
                }
            )
        elif name == "negative_bias":
            bins.append(
                {
                    "name": name,
                    "intent": "Observe negative bias.",
                    "predicate": {"op": "between", "args": [low, target]},
                }
            )
        else:
            bins.append(exact_bin(name, target))
    return bins


PROFILE = PrimitiveProfile(
    "bias_add", (Operand("value", "input_values"), Operand("bias", "bias_values")), "result",
    lambda values, spec: add_bias(*values, spec["result_data_type"], spec["bias_conversion"])[0],
    broadcast="bias",
)
