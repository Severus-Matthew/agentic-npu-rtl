"""Reference arithmetic and event traces for attention_scale."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Sequence, TypeVar

from ..model import scale_value, symbolic_scale as _symbolic_scale
from ....errors import CanonicalOperationError
from ....integer_arithmetic import wrap_integer as _wrap


if TYPE_CHECKING:
    import z3


def scale_score(score: int, multiplier: int, shift: int) -> tuple[int, int]:
    """Return the exact product and arithmetic floor-scaled score."""
    return scale_value(score, multiplier, shift)


def symbolic_scale(
    score: z3.ArithRef,
    multiplier: int,
    shift: int,
) -> tuple[z3.ArithRef, z3.ArithRef]:
    """Return the same two boundaries as symbolic integer expressions."""
    return _symbolic_scale(score, multiplier, shift)


def fixed_point_attention_scale_events(
    scores: Sequence[int],
    *,
    query_count: int,
    key_count: int,
    scale_multiplier: int,
    scale_shift: int,
    rounding: str,
    result_dtype: Mapping[str, Any],
    result_conversion: str,
) -> list[dict[str, Any]]:
    """Scale signed QK scores by multiplier/2**shift in coordinate order."""

    if len(scores) != query_count * key_count:
        raise CanonicalOperationError(
            "attention scale input count does not match Q by S shape"
        )
    if rounding != "arithmetic_floor":
        raise CanonicalOperationError(
            f"Unsupported attention-scale rounding {rounding!r}"
        )
    denominator = 1 << scale_shift
    events: list[dict[str, Any]] = []
    for index, raw_score in enumerate(scores):
        score = int(raw_score)
        product, shifted = scale_value(score, scale_multiplier, scale_shift)
        result_value = shifted
        if result_conversion == "wrap_twos_complement":
            result_value = _wrap(result_value, result_dtype)
        elif result_conversion != "exact":
            raise CanonicalOperationError(
                f"Unsupported attention-scale result conversion {result_conversion!r}"
            )
        fractional = product % denominator != 0
        events.append(
            {
                "coordinate": [index // key_count, index % key_count],
                "score": score,
                "scale_multiplier": scale_multiplier,
                "scale_shift": scale_shift,
                "exact_product": product,
                "fraction_discarded": fractional,
                "rounding_class": (
                    "exact"
                    if not fractional
                    else (
                        "positive_fraction_discarded"
                        if score > 0
                        else "negative_fraction_discarded"
                    )
                ),
                "shifted_value": shifted,
                "result_value": result_value,
            }
        )
    return events


Value = TypeVar("Value")


def identity_scale(score: Value, scaling: str) -> Value:
    """Apply the restricted attention profile's declared identity scaling."""
    if scaling != "none":
        raise CanonicalOperationError(
            f"Unsupported sparse-attention scaling {scaling!r}"
        )
    return score


def integer_attention_scale_events(
    qk_events: Sequence[Mapping[str, Any]], *, scaling: str
) -> list[dict[str, Any]]:
    """Apply the declared score scaling stage to canonical QK events."""

    if scaling != "none":
        raise CanonicalOperationError(
            f"Unsupported sparse-attention scaling {scaling!r}"
        )
    return [
        {
            **dict(event),
            "qk_score": int(event["result_value"]),
            "scale_mode": "none",
            "scaled_score": identity_scale(int(event["result_value"]), scaling),
        }
        for event in qk_events
    ]
