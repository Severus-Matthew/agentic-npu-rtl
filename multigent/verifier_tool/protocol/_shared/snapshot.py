"""Snapshot and failure helpers for protocol assertions."""

from __future__ import annotations

from typing import Any, Mapping

import re


def _safe(value: object) -> str:
    return re.sub(r"[^a-zA-Z0-9_]+", "_", str(value)).strip("_").lower() or "unnamed"


def _read(snapshot: Mapping[str, Any], name: str) -> int:
    if name not in snapshot:
        raise AssertionError(f"protocol snapshot is missing bound signal {name!r}")
    return int(snapshot[name])


def _transfer(snapshot: Mapping[str, Any], channel: Mapping[str, Any]) -> bool:
    ready = channel.get("ready")
    return bool(_read(snapshot, str(channel["valid"]))) and (
        True if ready in {None, ""} else bool(_read(snapshot, str(ready)))
    )


def _presented(snapshot: Mapping[str, Any], channel: Mapping[str, Any]) -> bool:
    return bool(_read(snapshot, str(channel["valid"])))


def _field(
    snapshot: Mapping[str, Any],
    channel: Mapping[str, Any],
    field: str,
    default: int = 0,
) -> int:
    name = channel.get("fields", {}).get(field)
    return _read(snapshot, str(name)) if name else default


def _fail(
    feature: str, detail: str, signals: list[str], snapshot: Mapping[str, Any]
) -> None:
    observed = {name: int(snapshot[name]) for name in signals if name in snapshot}
    raise AssertionError(
        f"feature={feature}; {detail}; related_signals={tuple(signals)!r}; observed={observed!r}"
    )


def _data_bytes(
    group: Mapping[str, Any], kind: str, snapshot: Mapping[str, Any] | None = None
) -> int | None:
    width = group.get("channels", {}).get(kind, {}).get("widths", {}).get("data")
    if not isinstance(width, int) and snapshot is not None:
        signal = group.get("channels", {}).get(kind, {}).get("fields", {}).get("data")
        observed_widths = getattr(snapshot, "widths", {})
        width = observed_widths.get(signal) if signal else None
    return (
        int(width) // 8
        if isinstance(width, int) and width > 0 and width % 8 == 0
        else None
    )
