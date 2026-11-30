"""Reference arithmetic and event traces for attention_mask."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Sequence

from ..model import mask_value, symbolic_mask as _symbolic_mask
from ....errors import CanonicalOperationError
from ....integer_arithmetic import wrap_integer as _wrap


if TYPE_CHECKING:
    import z3


def apply_mask(score: int, keep: int) -> int:
    return mask_value(score, keep)


def symbolic_mask(score: z3.ArithRef, keep: z3.ArithRef) -> z3.ArithRef:
    """Apply a binary keep input; the caller binds keep to its legal domain."""
    return _symbolic_mask(score, keep)


def binary_attention_mask_events(
    scores: Sequence[int],
    mask: Sequence[int],
    *,
    query_count: int,
    key_count: int,
    mask_mode: str,
    result_dtype: Mapping[str, Any],
    result_conversion: str,
) -> list[dict[str, Any]]:
    """Apply an independent binary-keep mask to signed scaled scores."""

    element_count = query_count * key_count
    if len(scores) != element_count or len(mask) != element_count:
        raise CanonicalOperationError(
            "attention mask input counts do not match Q by S shape"
        )
    if mask_mode != "binary_keep":
        raise CanonicalOperationError(f"Unsupported attention-mask mode {mask_mode!r}")
    if any(item not in {0, 1} for item in mask):
        raise CanonicalOperationError("binary_keep attention mask accepts only 0 and 1")
    events: list[dict[str, Any]] = []
    for index, (raw_score, raw_mask) in enumerate(zip(scores, mask)):
        score = int(raw_score)
        mask_bit = int(raw_mask)
        masked_score = mask_value(score, mask_bit)
        result_value = masked_score
        if result_conversion == "wrap_twos_complement":
            result_value = _wrap(result_value, result_dtype)
        elif result_conversion != "exact":
            raise CanonicalOperationError(
                f"Unsupported attention-mask result conversion {result_conversion!r}"
            )
        events.append(
            {
                "coordinate": [index // key_count, index % key_count],
                "scaled_score": score,
                "mask_value": mask_bit,
                "active": mask_bit == 1,
                "mask_mode": "binary_keep",
                "masked_score": masked_score,
                "result_value": result_value,
            }
        )
    return events


def integer_attention_mask_events(
    scaled_events: Sequence[Mapping[str, Any]],
    mask: Sequence[int],
    *,
    query_count: int,
    key_count: int,
    mask_mode: str,
) -> list[dict[str, Any]]:
    """Apply one explicit attention-mask stage to scaled score events."""

    if mask_mode != "binary_keep":
        raise CanonicalOperationError(
            f"Unsupported sparse-attention mask mode {mask_mode!r}"
        )
    if len(mask) != query_count * key_count or any(item not in {0, 1} for item in mask):
        raise CanonicalOperationError("binary_keep attention mask accepts only 0 and 1")
    result: list[dict[str, Any]] = []
    for event in scaled_events:
        query_index, key_index = map(int, event["coordinate"])
        active = bool(mask[query_index * key_count + key_index])
        result.append(
            {
                **dict(event),
                "active": active,
                "mask_mode": "binary_keep",
                "masked_score": mask_value(
                    event["scaled_score"] if active else 0, active
                ),
            }
        )
    return result
