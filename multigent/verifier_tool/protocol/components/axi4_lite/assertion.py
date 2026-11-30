"""AXI4-Lite channel and response accounting assertions."""

from __future__ import annotations

from typing import Any, Mapping

from typing import MutableMapping

from ..._shared.snapshot import _fail, _field, _presented, _safe, _transfer
from .contract import FIXED_FIELD_WIDTHS, DATA_WIDTHS
from ..._shared.widths import (
    check_signal_widths as _check_signal_widths,
    check_matching_memory_widths,
)


PENDING_STATE_KEYS = ("aw_ids", "pending_b", "pending_r", "w_count")


def _check_memory_widths(widths, root, feature_root, snapshot):
    check_matching_memory_widths(widths, root, feature_root, snapshot)
    if any(width not in DATA_WIDTHS for width in widths):
        _fail(
            f"{feature_root}.data_width_is_32_or_64",
            f"AXI4-Lite data width must be 32 or 64: {widths}",
            [],
            snapshot,
        )


def check_signal_widths(
    snapshot: Mapping[str, Any],
    group: Mapping[str, Any],
    state: MutableMapping[str, Any],
) -> None:
    _check_signal_widths(
        snapshot,
        group,
        state,
        fixed_fields=tuple(FIXED_FIELD_WIDTHS),
        check_group_widths=_check_memory_widths,
        strobe_width_feature="strobe_width_matches_data_bytes",
    )


def check_axi4_lite(
    snapshot: Mapping[str, Any],
    group: Mapping[str, Any],
    state: MutableMapping[str, Any],
) -> None:
    channels = group["channels"]
    root = f"protocol.{_safe(group['name'])}"
    aw, w = channels.get("write_address"), channels.get("write_data")
    b, ar, r = (
        channels.get("write_response"),
        channels.get("read_address"),
        channels.get("read_data"),
    )
    pending_b: list[int] = state.setdefault("pending_b", [])
    pending_r: list[int] = state.setdefault("pending_r", [])
    if b and _presented(snapshot, b):
        response = _field(snapshot, b, "resp")
        if response not in {0, 2, 3}:
            _fail(
                f"{root}.legal_lite_response_encoding",
                f"BRESP={response} is not legal AXI4-Lite",
                [b["fields"]["resp"]],
                snapshot,
            )
        if not pending_b:
            _fail(
                f"{root}.write_response_after_address_and_data",
                "BVALID preceded a paired AW and W transfer",
                [b["valid"]],
                snapshot,
            )
        bid = _field(snapshot, b, "id")
        if "id" in b["fields"] and bid != pending_b[0]:
            _fail(
                f"{root}.optional_id_return_and_in_order_completion",
                f"BID={bid} does not match oldest AWID={pending_b[0]}",
                [b["fields"]["id"]],
                snapshot,
            )
        if _transfer(snapshot, b):
            pending_b.pop(0)
    if r and _presented(snapshot, r):
        response = _field(snapshot, r, "resp")
        if response not in {0, 2, 3}:
            _fail(
                f"{root}.legal_lite_response_encoding",
                f"RRESP={response} is not legal AXI4-Lite",
                [r["fields"]["resp"]],
                snapshot,
            )
        if not pending_r:
            _fail(
                f"{root}.read_response_after_address",
                "RVALID preceded an AR transfer",
                [r["valid"]],
                snapshot,
            )
        rid = _field(snapshot, r, "id")
        if "id" in r["fields"] and rid != pending_r[0]:
            _fail(
                f"{root}.optional_id_return_and_in_order_completion",
                f"RID={rid} does not match oldest ARID={pending_r[0]}",
                [r["fields"]["id"]],
                snapshot,
            )
        if _transfer(snapshot, r):
            pending_r.pop(0)
    if aw and _transfer(snapshot, aw):
        state.setdefault("aw_ids", []).append(_field(snapshot, aw, "id"))
    if w and _transfer(snapshot, w):
        state["w_count"] = int(state.get("w_count", 0)) + 1
    paired = min(len(state.setdefault("aw_ids", [])), int(state.get("w_count", 0)))
    if paired:
        for _ in range(paired):
            pending_b.append(int(state["aw_ids"].pop(0)))
        state["w_count"] -= paired
    if ar and _transfer(snapshot, ar):
        pending_r.append(_field(snapshot, ar, "id"))
