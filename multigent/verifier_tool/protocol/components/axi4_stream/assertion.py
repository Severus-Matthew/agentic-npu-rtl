"""AXI4-Stream framing and payload qualification assertions."""

from __future__ import annotations

from typing import Any, Mapping

from typing import MutableMapping

from ..._shared.snapshot import _data_bytes, _fail, _field, _presented, _safe, _transfer
from .contract import FIXED_FIELD_WIDTHS, data_width_error
from ..._shared.widths import check_signal_widths as _check_signal_widths


PENDING_STATE_KEYS = ("open_packets",)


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
        data_width_error=data_width_error,
    )


def check_axi4_stream(
    snapshot: Mapping[str, Any],
    group: Mapping[str, Any],
    state: MutableMapping[str, Any],
) -> None:
    channel = group["channels"]["stream"]
    root = f"protocol.{_safe(group['name'])}"
    data_bytes = _data_bytes(group, "stream", snapshot)
    full_keep = (1 << data_bytes) - 1 if data_bytes else 0
    if _presented(snapshot, channel):
        keep = _field(snapshot, channel, "keep", full_keep)
        strobe = _field(snapshot, channel, "strb", keep)
        if strobe & ~keep:
            related = [
                name
                for name in (
                    channel.get("fields", {}).get("strb"),
                    channel.get("fields", {}).get("keep"),
                )
                if name
            ]
            _fail(
                f"{root}.strobe_is_subset_of_keep",
                f"TSTRB={strobe:#x} marks bytes whose TKEEP={keep:#x} bit is clear",
                related,
                snapshot,
            )
    if not _transfer(snapshot, channel):
        return
    fields = channel["fields"]
    if "last" not in fields:
        return
    identity = _field(snapshot, channel, "id")
    destination = _field(snapshot, channel, "dest")
    key = (identity, destination)
    open_packets = state.setdefault("open_packets", {})
    open_packets[key] = int(open_packets.get(key, 0)) + 1

    capabilities = group.get("capabilities", {})
    if capabilities.get("continuous_packets") is True:
        active_key = state.setdefault("continuous_packet_key", key)
        if key != tuple(active_key):
            _fail(
                f"{root}.continuous_packet_constraints_when_declared",
                f"stream key changed from {active_key!r} to {key!r} inside a continuous packet",
                [
                    name
                    for name in (
                        fields.get("id"),
                        fields.get("dest"),
                        fields.get("last"),
                    )
                    if name
                ],
                snapshot,
            )
        if keep != full_keep and not _field(snapshot, channel, "last"):
            _fail(
                f"{root}.continuous_packet_constraints_when_declared",
                "a nonterminal continuous-packet beat must keep every data byte",
                [name for name in (fields.get("keep"), fields.get("last")) if name],
                snapshot,
            )
        if strobe != keep:
            _fail(
                f"{root}.continuous_packet_constraints_when_declared",
                "a continuous-packet transfer cannot contain position bytes; effective TSTRB must equal TKEEP",
                [name for name in (fields.get("strb"), fields.get("keep")) if name],
                snapshot,
            )
        if _field(snapshot, channel, "last") and keep & (keep + 1):
            _fail(
                f"{root}.continuous_packet_constraints_when_declared",
                f"terminal continuous-packet TKEEP={keep:#x} is not a contiguous low-byte prefix",
                [name for name in (fields.get("keep"), fields.get("last")) if name],
                snapshot,
            )
    if _field(snapshot, channel, "last"):
        open_packets.pop(key, None)
        if capabilities.get("continuous_packets") is True:
            state.pop("continuous_packet_key", None)
