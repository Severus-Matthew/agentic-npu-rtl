"""Bit-accurate fixed-point Softmax over caller-supplied Z3 row inputs."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import z3


def _symbolic_reciprocal(total, active, division, exp_fraction_bits):
    df = division["denominator_fraction_bits"]
    rf = division["reciprocal_fraction_bits"]
    denominator = total / (1 << (exp_fraction_bits - df))
    reciprocal = z3.IntVal(0)
    for msb in range(df, division["denominator_width"]):
        # For a legal active row the maximum contributes exp(0).
        fraction = (denominator / (1 << max(0, msb - 3))) % 8
        seed_denominator = 17 + 2 * fraction
        seed_numerator = (1 << rf) * 16
        seed = seed_numerator / seed_denominator + z3.If(
            2 * (seed_numerator % seed_denominator) >= seed_denominator, 1, 0
        )
        candidate = seed / (1 << (msb - df))
        reciprocal = z3.If(denominator >= (1 << msb), candidate, reciprocal)
    guards = [z3.Implies(active, denominator >= max(8, 1 << df))]
    for _ in range(division["iterations"]):
        correction = (2 << rf) - (denominator * reciprocal) / (1 << df)
        guards.append(z3.Implies(active, correction >= 0))
        reciprocal = ((reciprocal * correction) / (1 << rf)) % (
            1 << division["reciprocal_width"]
        )
    return reciprocal, guards


def symbolic_softmax_row(
    scores: Sequence[z3.ArithRef],
    mask: Sequence[z3.ArithRef],
    spec: Mapping[str, Any],
) -> tuple[tuple[z3.ArithRef, ...], tuple[z3.BoolRef, ...]]:
    """Build row probabilities and legal-mask/reciprocal constraints."""
    if len(scores) != len(mask):
        raise ValueError("Softmax row scores and mask must have the same length")
    if not scores:
        return (), ()

    guards = [z3.Or(bit == 0, bit == 1) for bit in mask]
    maximum = z3.IntVal(0)
    active = z3.BoolVal(False)
    for score, bit in zip(scores, mask, strict=True):
        maximum = z3.If(
            z3.And(bit == 1, z3.Or(z3.Not(active), score > maximum)), score, maximum
        )
        active = z3.Or(active, bit == 1)

    table = spec["exp_lut"]
    clipped = table[-1] if spec["clipping"] == "clamp" else 0
    weights = []
    for score, bit in zip(scores, mask, strict=True):
        index = ((maximum - score) * spec["delta_scale_multiplier"]) / (
            1 << spec["delta_scale_shift"]
        )
        weight = z3.IntVal(clipped)
        for table_index, entry in enumerate(table):
            weight = z3.If(index == table_index, entry, weight)
        weights.append(z3.If(bit == 1, weight, 0))

    total = z3.Sum(weights)
    division = spec["division"]
    output_scale = spec["output_scale"]
    if division["kind"] == "exact_divide":
        denominator = z3.If(active, total, 1)
        raw_values = []
        for weight in weights:
            numerator = weight * output_scale
            quotient, remainder = numerator / denominator, numerator % denominator
            if spec["rounding"] == "nearest_even":
                quotient = quotient + z3.If(
                    z3.Or(
                        2 * remainder > denominator,
                        z3.And(2 * remainder == denominator, quotient % 2 == 1),
                    ),
                    1,
                    0,
                )
            raw_values.append(quotient)
    else:
        reciprocal, rounding_guards = _symbolic_reciprocal(
            total, active, division, spec["exp_fraction_bits"]
        )
        guards.extend(rounding_guards)
        denominator = 1 << (
            spec["exp_fraction_bits"] + division["reciprocal_fraction_bits"]
        )
        raw_values = [
            weight * reciprocal * output_scale / denominator for weight in weights
        ]

    maximum_output = spec["output_maximum"]
    return tuple(
        z3.If(active, z3.If(value > maximum_output, maximum_output, value), 0)
        for value in raw_values
    ), tuple(guards)
