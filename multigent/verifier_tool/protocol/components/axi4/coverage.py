"""Coverage classifiers for AXI4 bursts, addresses and outstanding IDs."""

from __future__ import annotations

from typing import Any, Mapping

from ..._shared.axi_addressing import axi_transfer_windows
from ..._shared.applicability import (
    apply_memory_group_applicability,
    capability_bins,
    diagnostic_bin,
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


def _address_hits(
    template: str, snapshot: Mapping[str, Any], bindings: Mapping[str, Any]
) -> list[str]:
    channel = {
        "valid": bindings["valid"],
        "ready": bindings["ready"],
        "fields": bindings["fields"],
    }
    if not transfer(snapshot, channel):
        return []
    address = field(snapshot, channel, "addr")
    length = field(snapshot, channel, "len")
    size = field(snapshot, channel, "size")
    burst = field(snapshot, channel, "burst")
    if template == "axi4_burst_type":
        return (
            [{0: "fixed", 1: "incrementing", 2: "wrapping"}[burst]]
            if burst in {0, 1, 2}
            else []
        )
    if template == "axi4_burst_length":
        beats = length + 1
        return [
            (
                "single"
                if beats == 1
                else "two_to_sixteen" if beats <= 16 else "seventeen_to_256"
            )
        ]
    if template == "axi4_transfer_size":
        transfer_bytes = 1 << size
        data_width = bindings.get("data_width")
        if not isinstance(data_width, int):
            data_kind = (
                "write_data"
                if bindings.get("protocol_channel") == "write_address"
                else "read_data"
            )
            data_signal = (
                bindings.get("channels", {})
                .get(data_kind, {})
                .get("fields", {})
                .get("data")
            )
            data_width = getattr(snapshot, "widths", {}).get(data_signal)
        bus_bytes = (
            int(data_width) // 8
            if isinstance(data_width, int) and data_width > 0
            else None
        )
        hits = ["one_byte"] if transfer_bytes == 1 else []
        if bus_bytes is not None:
            if transfer_bytes < bus_bytes and transfer_bytes > 1:
                hits.append("narrow")
            if transfer_bytes == bus_bytes:
                hits.append("full_width")
        return hits
    if template == "axi4_alignment":
        return ["aligned" if address % (1 << size) == 0 else "unaligned"]
    if template == "axi4_4k_boundary":
        windows = axi_transfer_windows(
            {"addr": address, "len": length, "size": size, "burst": burst}
        )
        page = windows[0][0] >> 12
        if any(low >> 12 != page or high >> 12 != page for low, high in windows):
            return ["would_cross_boundary"]
        last = max(high for _, high in windows)
        return [
            "ends_at_boundary" if (last & 0xFFF) == 0xFFF else "ends_before_boundary"
        ]
    return []


def _outstanding(
    state_store: dict[str, Any],
    obligation_id: str,
    snapshot: Mapping[str, Any],
    bindings: Mapping[str, Any],
) -> list[str]:
    state = state_store.setdefault(f"outstanding:{obligation_id}", [])
    channels = bindings["channels"]
    for kind in ("write_address", "read_address"):
        channel = channels.get(kind)
        if channel and transfer(snapshot, channel):
            state.append((kind, field(snapshot, channel, "id")))
    b = channels.get("write_response")
    if b and transfer(snapshot, b):
        bid = field(snapshot, b, "id")
        match = next(
            (i for i, item in enumerate(state) if item == ("write_address", bid)), None
        )
        if match is not None:
            state.pop(match)
    r = channels.get("read_data")
    if r and transfer(snapshot, r) and field(snapshot, r, "last"):
        rid = field(snapshot, r, "id")
        match = next(
            (i for i, item in enumerate(state) if item == ("read_address", rid)), None
        )
        if match is not None:
            state.pop(match)
    if len(state) == 1:
        return ["one"]
    if len(state) >= 2:
        ids = {item[1] for item in state}
        return ["multiple_same_id" if len(ids) == 1 else "multiple_ids"]
    return []


_ADDRESS_TEMPLATES = (
    "axi4_4k_boundary",
    "axi4_burst_type",
    "axi4_burst_length",
    "axi4_transfer_size",
    "axi4_alignment",
)


def _address(sample):
    return _address_hits(sample.template, sample.snapshot, sample.bindings)


SAMPLERS = {
    **dict.fromkeys(_ADDRESS_TEMPLATES, _address),
    "axi4_write_strobe": lambda s: strobe_hits(s.snapshot, s.bindings),
    "axi4_write_channel_order": lambda s: write_order(
        s.state, s.cycle, s.identity, s.snapshot, s.bindings
    ),
    "axi4_response_code": lambda s: response_hits(s.snapshot, s.bindings, lite=False),
    "axi4_outstanding_depth": lambda s: _outstanding(
        s.state, s.identity, s.snapshot, s.bindings
    ),
    "axi4_sideband_partition": lambda s: field_partition_hits(s.snapshot, s.bindings),
}


def _channel_field_capability_bins(
    group: Mapping[str, Any], channel: Mapping[str, Any], field: str
) -> tuple[set[str] | None, str]:
    """Resolve a field partition per protocol channel, then fall back to legacy group bins."""

    capabilities = group.get("capabilities", {})
    if not isinstance(capabilities, Mapping):
        capabilities = {}
    by_channel = capabilities.get("sideband_bins_by_channel")
    if by_channel is not None:
        if not isinstance(by_channel, Mapping):
            raise ValueError(
                "AXI4 capability sideband_bins_by_channel must be a mapping"
            )
        channel_key = str(channel.get("kind", ""))
        channel_bins = by_channel.get(channel_key)
        if channel_bins is None:
            channel_bins = by_channel.get(str(channel.get("name", "")))
        if channel_bins is not None:
            if not isinstance(channel_bins, Mapping):
                raise ValueError(
                    "AXI4 capability sideband_bins_by_channel."
                    f"{channel_key} must be a mapping"
                )
            if field in channel_bins:
                return (
                    capability_bins(channel_bins[field]),
                    "protocol_capability.sideband_bins_by_channel."
                    f"{channel_key}.{field}",
                )
    return (
        capability_bins(capabilities.get(f"{field}_bins")),
        f"protocol_capability.{field}_bins",
    )


def prepare_channel_bindings(template, group, channel, bindings):
    if template == "axi4_transfer_size":
        data_kind = "write_data" if channel["kind"] == "write_address" else "read_data"
        bindings["data_width"] = (
            group["channels"].get(data_kind, {}).get("widths", {}).get("data")
        )


def apply_applicability(template, item, group, channel=None, field=None):
    capabilities = group.get("capabilities", {})
    if template == "axi4_outstanding_depth" and not any(
        "id" in entry["fields"] for entry in group["channels"].values()
    ):
        item["bins"] = [
            (
                diagnostic_bin(spec, "protocol group has no physical ID field")
                if spec["name"] == "multiple_ids"
                else spec
            )
            for spec in item["bins"]
        ]
    if channel is None:
        apply_memory_group_applicability(template, item, capabilities, "axi4")
        return
    if template == "axi4_sideband_partition":
        allowed, basis = _channel_field_capability_bins(group, channel, field)
        if allowed is not None:
            if not allowed or not allowed <= {"zero", "nonzero"}:
                raise ValueError(f"AXI4 capability {basis} must select zero/nonzero")
            restrict_to_capability_bins(item, allowed, basis)
        return
    if template == "axi4_transfer_size":
        data_width = item["bindings"].get("data_width")
        if isinstance(data_width, int) and data_width // 8 <= 2:
            item["bins"] = [
                (
                    diagnostic_bin(
                        spec, "data bus has no distinct multi-byte narrow size"
                    )
                    if spec["name"] == "narrow"
                    else spec
                )
                for spec in item["bins"]
            ]
    if template == "axi4_write_strobe":
        restrict_to_capability_bins(
            item,
            capability_bins(capabilities.get("write_strobe_bins")),
            "protocol_capability.write_strobe_bins",
        )
    key = {
        "axi4_4k_boundary": "boundary_bins",
        "axi4_burst_type": "burst_type_bins",
        "axi4_burst_length": "burst_length_bins",
        "axi4_transfer_size": "transfer_size_bins",
        "axi4_alignment": "alignment_bins",
    }.get(template)
    if key is not None:
        allowed = capability_bins(capabilities.get(key))
        if allowed is not None:
            defined = {str(spec["name"]) for spec in item["bins"]}
            if not allowed or not allowed <= defined:
                raise ValueError(
                    f"AXI4 capability {key} must select known {template} bins; got {sorted(allowed)}"
                )
            restrict_to_capability_bins(item, allowed, f"protocol_capability.{key}")
