"""Common helpers for resolving declared arithmetic types and objects."""

from __future__ import annotations

from typing import Any, Mapping


class ArithmeticMetadataError(ValueError):
    """An explicit arithmetic declaration is invalid; never use legacy defaults."""


def _named(items: Any, name: str, label: str) -> Mapping[str, Any]:
    matches = [
        item for item in items if isinstance(item, Mapping) and item.get("name") == name
    ]
    if len(matches) != 1:
        raise ArithmeticMetadataError(
            f"{label} {name!r} must reference exactly one declared item"
        )
    return matches[0]


def _dtype(architecture: Mapping[str, Any], name: str) -> dict[str, Any]:
    item = _named(architecture.get("data_types", []), name, "data type")
    width, signed = item.get("width_bits"), item.get("signed")
    if (
        not isinstance(width, int)
        or isinstance(width, bool)
        or width <= 0
        or not isinstance(signed, bool)
    ):
        raise ArithmeticMetadataError(
            f"data type {name!r} needs a positive integer width and boolean signed"
        )
    return {"name": name, "width_bits": width, "signed": signed}


def _type_bounds(dtype: Mapping[str, Any]) -> tuple[int, int]:
    width = int(dtype["width_bits"])
    return (
        (-(1 << (width - 1)), (1 << (width - 1)) - 1)
        if bool(dtype["signed"])
        else (0, (1 << width) - 1)
    )
