"""Explicit normalization boundary for restricted integer attention."""

from __future__ import annotations

from typing import Any, Mapping, Sequence, TypeVar

from ...errors import CanonicalOperationError


Value = TypeVar("Value")


def normalize_weight(value: Value, normalization: str) -> Value:
    """Apply the declared pass-through normalization to one supplied value."""
    if normalization != "none":
        raise CanonicalOperationError(
            f"Unsupported sparse-attention normalization {normalization!r}"
        )
    return value


def integer_attention_normalization_events(
    masked_events: Sequence[Mapping[str, Any]], *, normalization: str
) -> list[dict[str, Any]]:
    """Apply the declared normalization boundary to masked scores."""

    if normalization != "none":
        raise CanonicalOperationError(
            f"Unsupported sparse-attention normalization {normalization!r}"
        )
    return [
        {
            **dict(event),
            "normalization_mode": "none",
            "normalized_weight": normalize_weight(
                int(event["masked_score"]), normalization
            ),
        }
        for event in masked_events
    ]
