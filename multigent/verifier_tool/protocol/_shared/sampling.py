"""Common protocol snapshot and AXI channel classifiers."""

from __future__ import annotations

from typing import Any, Mapping


def read(snapshot: Mapping[str, Any], name: str) -> int:
    if name not in snapshot:
        raise ValueError(f"protocol coverage snapshot is missing {name!r}")
    return int(snapshot[name])


def transfer(snapshot: Mapping[str, Any], channel: Mapping[str, Any]) -> bool:
    ready = channel.get("ready")
    return bool(read(snapshot, str(channel["valid"]))) and (
        True if ready in {None, ""} else bool(read(snapshot, str(ready)))
    )


def field(
    snapshot: Mapping[str, Any],
    channel: Mapping[str, Any],
    field: str,
    default: int = 0,
) -> int:
    name = channel.get("fields", {}).get(field)
    return read(snapshot, str(name)) if name else default


def strobe_hits(snapshot: Mapping[str, Any], bindings: Mapping[str, Any]) -> list[str]:
    channel = {
        "valid": bindings["valid"],
        "ready": bindings["ready"],
        "fields": bindings["fields"],
    }
    if not transfer(snapshot, channel):
        return []
    value = field(snapshot, channel, "strb")
    width = bindings.get("widths", {}).get("strb")
    if not isinstance(width, int):
        width = getattr(snapshot, "widths", {}).get(
            bindings.get("fields", {}).get("strb")
        )
    full = (1 << int(width)) - 1 if isinstance(width, int) and width > 0 else None
    return [
        (
            "all_zero"
            if value == 0
            else "full" if full is not None and value == full else "sparse"
        )
    ]


def field_partition_hits(
    snapshot: Mapping[str, Any], bindings: Mapping[str, Any]
) -> list[str]:
    channel = {
        "valid": bindings["valid"],
        "ready": bindings["ready"],
        "fields": bindings["fields"],
    }
    if not transfer(snapshot, channel):
        return []
    value = read(snapshot, str(bindings["signal"]))
    return ["zero" if value == 0 else "nonzero"]


def write_order(
    state_store: dict[str, Any],
    cycle: int,
    obligation_id: str,
    snapshot: Mapping[str, Any],
    bindings: Mapping[str, Any],
) -> list[str]:
    channels = bindings["channels"]
    aw, w = channels["write_address"], channels["write_data"]
    state = state_store.setdefault(
        f"write_order:{obligation_id}", {"aw": [], "w": [], "in_w": False}
    )
    aw_fire = transfer(snapshot, aw)
    w_fire = transfer(snapshot, w)
    if aw_fire:
        state["aw"].append(cycle)
    if w_fire and not state["in_w"]:
        state["w"].append(cycle)
    if w_fire:
        last_name = w.get("fields", {}).get("last")
        state["in_w"] = bool(last_name and not field(snapshot, w, "last"))
    hits: list[str] = []
    while state["aw"] and state["w"]:
        aw_cycle, w_cycle = state["aw"].pop(0), state["w"].pop(0)
        hits.append(
            "same_cycle"
            if aw_cycle == w_cycle
            else "address_first" if aw_cycle < w_cycle else "data_first"
        )
    return hits


def response_hits(
    snapshot: Mapping[str, Any], bindings: Mapping[str, Any], lite: bool
) -> list[str]:
    channel = {
        "valid": bindings["valid"],
        "ready": bindings["ready"],
        "fields": bindings["fields"],
    }
    if not transfer(snapshot, channel):
        return []
    value = field(snapshot, channel, "resp")
    names = {0: "okay", 2: "slverr", 3: "decerr"}
    if not lite:
        names[1] = "exokay"
    return [names[value]] if value in names else []
