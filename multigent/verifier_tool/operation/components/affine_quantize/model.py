"""Exact fixed-point affine quantization and its classification evidence."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from ..._shared.primitive_profile import Operand, PrimitiveProfile
from ...errors import CanonicalOperationError
from ...integer_arithmetic import integer_bounds

if TYPE_CHECKING:
    import z3


def _round_divide_nearest_even(numerator: int, denominator: int) -> int:
    """Round an exact signed rational to nearest, resolving ties to even."""

    if denominator <= 0:
        raise CanonicalOperationError("quantization denominator must be positive")
    sign = -1 if numerator < 0 else 1
    quotient, remainder = divmod(abs(numerator), denominator)
    doubled = remainder * 2
    if doubled > denominator or (doubled == denominator and quotient % 2 == 1):
        quotient += 1
    return sign * quotient


def affine_quantize(
    value: int,
    stage: Mapping[str, Any],
    dtype: Mapping[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Apply the supported per-tensor fixed-point affine quantizer exactly."""

    multiplier = int(stage["scale_multiplier"])
    shift = int(stage["scale_shift"])
    denominator = 1 << shift
    numerator = int(value) * multiplier
    scaled = _round_divide_nearest_even(numerator, denominator)
    raw_quantized = scaled + int(stage["zero_point"])
    low, high = integer_bounds(dtype)
    quantized = min(max(raw_quantized, low), high)
    classes = ["exact" if numerator % denominator == 0 else "rounded"]
    if int(stage["zero_point"]) != 0:
        classes.append("nonzero_zero_point")
    if raw_quantized < low:
        classes.append("negative_saturation")
    elif raw_quantized > high:
        classes.append("positive_saturation")
    return quantized, {
        "input": int(value),
        "scale_multiplier": multiplier,
        "scale_shift": shift,
        "zero_point": int(stage["zero_point"]),
        "scaled": scaled,
        "raw_quantized": raw_quantized,
        "quantized": quantized,
        "classes": classes,
    }


def symbolic_affine_quantize(
    value: z3.ArithRef,
    stage: Mapping[str, Any],
    dtype: Mapping[str, Any],
) -> z3.ArithRef:
    import z3

    numerator = value * int(stage["scale_multiplier"])
    denominator = 1 << int(stage["scale_shift"])
    magnitude = z3.If(numerator < 0, -numerator, numerator)
    quotient = magnitude / denominator
    remainder = magnitude % denominator
    rounded_magnitude = z3.If(
        2 * remainder < denominator,
        quotient,
        z3.If(
            2 * remainder > denominator,
            quotient + 1,
            z3.If(quotient % 2 == 0, quotient, quotient + 1),
        ),
    )
    rounded = z3.If(numerator < 0, -rounded_magnitude, rounded_magnitude)
    shifted = rounded + int(stage["zero_point"])
    low, high = integer_bounds(dtype)
    return z3.If(shifted < low, low, z3.If(shifted > high, high, shifted))


def coverage_bin_names(stage: Mapping[str, Any]) -> tuple[str, ...]:
    """List the quantizer's bin classes under its declared scale and zero point."""
    denominator = 1 << int(stage["scale_shift"])
    names = ["exact"]
    if int(stage["scale_multiplier"]) % denominator != 0:
        names.append("rounded")
    if int(stage["zero_point"]) != 0:
        names.append("nonzero_zero_point")
    names.extend(("negative_saturation", "positive_saturation"))
    return tuple(names)


PROFILE = PrimitiveProfile(
    "affine_quantize", (Operand("value", "input_values"),), "result",
    lambda values, spec: affine_quantize(values[0], spec, spec["result_data_type"])[0],
    aliases=("affine_quantization",),
)
