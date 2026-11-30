"""Shared traversal for checking accepted standard-interface signal widths."""

from __future__ import annotations

from typing import Any, Callable, Mapping, MutableMapping

from ...pool.role_pool.standard_protocols import standard_field_width
from .memory_contract import memory_data_width_error
from .snapshot import _fail, _safe


def check_matching_memory_widths(
    widths: list[int], root: str, feature_root: str, snapshot: Mapping[str, Any]
) -> None:
    if len(set(widths)) > 1:
        _fail(root, f"read/write data widths differ: {widths}", [], snapshot)


def check_signal_widths(
    snapshot: Mapping[str, Any],
    group: Mapping[str, Any],
    state: MutableMapping[str, Any],
    *,
    fixed_fields: tuple[str, ...] = (),
    data_width_error: Callable[[int], str | None] = memory_data_width_error,
    check_group_widths: (
        Callable[[list[int], str, str, Mapping[str, Any]], None] | None
    ) = None,
    strobe_width_feature: str | None = None,
) -> None:
    if state.get("widths_checked"):
        return
    widths = getattr(snapshot, "widths", {})
    if not widths:
        return
    profile = str(group["profile"])
    feature_root = f"protocol.{_safe(group['name'])}"
    root = f"{feature_root}.standard_signal_widths"
    data_widths: list[tuple[str, int]] = []
    for channel in group["channels"].values():
        for control in ("valid", "ready"):
            raw_name = channel.get(control)
            if raw_name in {None, ""}:
                continue
            name = str(raw_name)
            if int(widths.get(name, 0)) != 1:
                _fail(
                    root,
                    f"{name} must be one bit, got {widths.get(name)!r}",
                    [name],
                    snapshot,
                )
        for field, name in channel["fields"].items():
            width = int(widths.get(name, 0))
            if field in fixed_fields:
                expected = standard_field_width(profile, group, field, channel=channel)
                if expected is not None and width != expected:
                    _fail(
                        root,
                        f"{field} must be {expected} bits, got {width}",
                        [name],
                        snapshot,
                    )
            if field == "data":
                error = data_width_error(width)
                if error is not None:
                    _fail(root, error, [name], snapshot)
                data_widths.append((str(channel["kind"]), width))
                for mask in ("strb", "keep"):
                    mask_name = channel["fields"].get(mask)
                    if mask_name and int(widths.get(mask_name, 0)) * 8 != width:
                        feature = (
                            f"{feature_root}.{strobe_width_feature}"
                            if strobe_width_feature is not None and mask == "strb"
                            else root
                        )
                        _fail(
                            feature,
                            f"{mask} width must equal data bytes {width // 8}",
                            [name, mask_name],
                            snapshot,
                        )
    if check_group_widths is not None:
        memory_widths = [
            width for kind, width in data_widths if kind in {"write_data", "read_data"}
        ]
        check_group_widths(memory_widths, root, feature_root, snapshot)
    state["widths_checked"] = True
