"""Coverage classifiers for AXI4-Stream framing and sideband activity."""

from __future__ import annotations

from typing import Any, Mapping

from ..._shared.applicability import diagnostic_bin
from ..._shared.sampling import field, read
from .packet_length import apply_packet_length_applicability, sample_packet_length


def _axis_hits(
    state_store: dict[str, Any],
    cycle: int,
    template: str,
    snapshot: Mapping[str, Any],
    bindings: Mapping[str, Any],
) -> list[str]:
    channel = {
        "valid": bindings["valid"],
        "ready": bindings["ready"],
        "fields": bindings["fields"],
    }
    valid = bool(read(snapshot, str(channel["valid"])))
    ready_name = channel.get("ready")
    ready = True if ready_name in {None, ""} else bool(read(snapshot, str(ready_name)))
    fire = valid and ready
    identity = field(snapshot, channel, "id")
    destination = field(snapshot, channel, "dest")
    stream_key = (identity, destination)
    state = state_store.setdefault(
        f"axis:{bindings['protocol_group']}",
        {"beats": {}, "last_cycle": {}},
    )
    if template == "axis_stall_position":
        if not (valid and not ready):
            return []
        if "last" in channel["fields"] and field(snapshot, channel, "last"):
            return ["last_beat"]
        beats = int(state["beats"].get(stream_key, 0))
        return ["first_beat" if beats == 0 else "middle_beat"]
    if not fire:
        return []
    if template == "axis_packet_length":
        return sample_packet_length(
            state["beats"], stream_key, last=bool(field(snapshot, channel, "last"))
        )
    elif template == "axis_keep_pattern":
        value = field(snapshot, channel, "keep")
        width = bindings.get("widths", {}).get("keep")
        full = (1 << int(width)) - 1 if isinstance(width, int) and width > 0 else None
        if value == 0 and field(snapshot, channel, "last"):
            return ["empty_last"]
        return ["full" if full is not None and value == full else "partial"]
    elif template == "axis_back_to_back_packets":
        hits: list[str] = []
        last_cycle = state["last_cycle"].get(stream_key)
        if last_cycle is not None:
            hits.append("no_gap" if cycle == int(last_cycle) + 1 else "with_gap")
            state["last_cycle"].pop(stream_key, None)
        if field(snapshot, channel, "last"):
            state["last_cycle"][stream_key] = cycle
        return hits
    elif template == "axis_sideband_partition":
        value = read(snapshot, str(bindings["signal"]))
        return ["zero" if value == 0 else "nonzero"]
    return []


def _sample(sample):
    return _axis_hits(
        sample.state, sample.cycle, sample.template, sample.snapshot, sample.bindings
    )


SAMPLERS = dict.fromkeys(
    (
        "axis_packet_length",
        "axis_keep_pattern",
        "axis_stall_position",
        "axis_back_to_back_packets",
        "axis_sideband_partition",
    ),
    _sample,
)


def channel_is_applicable(template, channel):
    return template != "axis_stall_position" or channel.get("ready") not in {None, ""}


def apply_applicability(template, item, group, channel=None, field=None):
    if template == "axis_packet_length":
        apply_packet_length_applicability(item, group.get("capabilities", {}))
    if template == "axis_stall_position" and "last" not in channel["fields"]:
        item["bins"] = [
            (
                diagnostic_bin(spec, "AXI4-Stream TLAST is absent")
                if spec["name"] == "last_beat"
                else spec
            )
            for spec in item["bins"]
        ]
