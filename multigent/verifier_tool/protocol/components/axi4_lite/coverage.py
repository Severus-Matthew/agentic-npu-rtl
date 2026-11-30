"""Coverage classifiers for AXI4-Lite channel, address and response activity."""

from __future__ import annotations

from typing import Any, Mapping

from ..._shared.applicability import (
    apply_memory_group_applicability,
    capability_bins,
    restrict_to_capability_bins,
)
from ..._shared.sampling import (
    field,
    field_partition_hits,
    response_hits,
    strobe_hits,
    transfer,
    write_order,
)


def _lite_address_hits(
    snapshot: Mapping[str, Any], bindings: Mapping[str, Any]
) -> list[str]:
    channel = {
        "valid": bindings["valid"],
        "ready": bindings["ready"],
        "fields": bindings["fields"],
    }
    if not transfer(snapshot, channel):
        return []
    value = field(snapshot, channel, "addr")
    channels = bindings.get("channels", {})
    data_width = None
    for kind in ("write_data", "read_data"):
        candidate = channels.get(kind, {}).get("widths", {}).get("data")
        if isinstance(candidate, int):
            data_width = candidate
            break
    bus_bytes = data_width // 8 if data_width else 4
    hits = ["zero"] if value == 0 else []
    hits.append("aligned" if value % bus_bytes == 0 else "unaligned")
    if (value & 0xFFF) < bus_bytes or (value & 0xFFF) >= 0x1000 - bus_bytes:
        hits.append("page_edge")
    return hits


def _lite_outstanding(
    state_store: dict[str, Any],
    obligation_id: str,
    snapshot: Mapping[str, Any],
    bindings: Mapping[str, Any],
) -> list[str]:
    key = f"lite_outstanding:{obligation_id}"
    count = int(state_store.get(key, 0))
    channels = bindings["channels"]
    for kind in ("write_address", "read_address"):
        channel = channels.get(kind)
        if channel and transfer(snapshot, channel):
            count += 1
    b = channels.get("write_response")
    if b and transfer(snapshot, b):
        count = max(0, count - 1)
    r = channels.get("read_data")
    if r and transfer(snapshot, r):
        count = max(0, count - 1)
    state_store[key] = count
    return ["multiple" if count >= 2 else "one"] if count else []


def _lite_concurrency(
    snapshot: Mapping[str, Any], bindings: Mapping[str, Any]
) -> list[str]:
    aw, ar = bindings["channels"]["write_address"], bindings["channels"]["read_address"]
    aw_fire, ar_fire = transfer(snapshot, aw), transfer(snapshot, ar)
    if aw_fire and ar_fire:
        return ["simultaneous"]
    if aw_fire:
        return ["write_only_cycle"]
    if ar_fire:
        return ["read_only_cycle"]
    return []


SAMPLERS = {
    "axi_lite_write_channel_order": lambda s: write_order(
        s.state, s.cycle, s.identity, s.snapshot, s.bindings
    ),
    "axi_lite_write_strobe": lambda s: strobe_hits(s.snapshot, s.bindings),
    "axi_lite_response_code": lambda s: response_hits(
        s.snapshot, s.bindings, lite=True
    ),
    "axi_lite_read_write_concurrency": lambda s: _lite_concurrency(
        s.snapshot, s.bindings
    ),
    "axi_lite_address_partition": lambda s: _lite_address_hits(s.snapshot, s.bindings),
    "axi_lite_protection_partition": lambda s: field_partition_hits(
        s.snapshot, s.bindings
    ),
    "axi_lite_outstanding_depth": lambda s: _lite_outstanding(
        s.state, s.identity, s.snapshot, s.bindings
    ),
}


def apply_applicability(template, item, group, channel=None, field=None):
    capabilities = group.get("capabilities", {})
    if channel is None:
        apply_memory_group_applicability(template, item, capabilities, "axi_lite")
        if (
            template == "axi_lite_read_write_concurrency"
            and capabilities.get("read_write_concurrency") is False
        ):
            restrict_to_capability_bins(
                item,
                {"write_only_cycle", "read_only_cycle"},
                "protocol_capability.read_write_concurrency=false",
            )
        return
    key = {
        "axi_lite_protection_partition": "protection_bins",
        "axi_lite_address_partition": "address_bins",
        "axi_lite_write_strobe": "write_strobe_bins",
    }.get(template)
    if key is not None:
        restrict_to_capability_bins(
            item, capability_bins(capabilities.get(key)), f"protocol_capability.{key}"
        )
