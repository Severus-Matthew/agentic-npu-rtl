"""AXI4 burst, channel and request/response assertions."""

from __future__ import annotations

from typing import Any, Mapping

from typing import MutableMapping

from ..._shared.snapshot import _data_bytes, _fail, _field, _presented, _safe, _transfer
from ..._shared.axi_addressing import (
    axi_burst_crosses_4k,
    axi_lane_mask,
    axi_transfer_windows,
)
from .contract import FIXED_FIELD_WIDTHS
from ..._shared.widths import (
    check_signal_widths as _check_signal_widths,
    check_matching_memory_widths,
)


PENDING_STATE_KEYS = ("aw", "w_current", "w_bursts", "pending_b", "reads")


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
        check_group_widths=check_matching_memory_widths,
    )


def _check_address(
    profile: str,
    group: Mapping[str, Any],
    channel: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> dict[str, int]:
    kind = str(channel["kind"])
    feature_root = f"protocol.{_safe(group['name'])}"
    address = _field(snapshot, channel, "addr")
    length = _field(snapshot, channel, "len")
    size = _field(snapshot, channel, "size")
    burst = _field(snapshot, channel, "burst")
    signals = [channel["fields"][name] for name in ("addr", "len", "size", "burst")]
    if burst not in {0, 1, 2}:
        _fail(
            f"{feature_root}.legal_burst_encoding",
            f"AxBURST={burst} is reserved",
            signals,
            snapshot,
        )
    if burst in {0, 2} and length > 15:
        _fail(
            f"{feature_root}.legal_burst_length",
            f"FIXED/WRAP burst has {length + 1} beats; maximum is 16",
            signals,
            snapshot,
        )
    if burst == 2 and length not in {1, 3, 7, 15}:
        _fail(
            f"{feature_root}.wrap_length_and_alignment",
            f"WRAP AxLEN={length} does not encode 2, 4, 8, or 16 beats",
            signals,
            snapshot,
        )
    data_kind = "write_data" if kind == "write_address" else "read_data"
    bus_bytes = _data_bytes(group, data_kind, snapshot)
    bytes_per_beat = 1 << size
    if bus_bytes is not None and bytes_per_beat > bus_bytes:
        _fail(
            f"{feature_root}.transfer_size_within_data_bus",
            f"transfer bytes {bytes_per_beat} exceed data-bus bytes {bus_bytes}",
            signals,
            snapshot,
        )
    if burst == 2 and address % bytes_per_beat:
        _fail(
            f"{feature_root}.wrap_length_and_alignment",
            f"WRAP address {address:#x} is not aligned to {bytes_per_beat} bytes",
            signals,
            snapshot,
        )
    beats = length + 1
    raw_lock = _field(snapshot, channel, "lock")
    lock_metadata = channel.get("field_metadata", {}).get("lock", {})
    lock_encoding = (
        str(lock_metadata.get("physical_encoding", ""))
        if isinstance(lock_metadata, Mapping)
        else ""
    )
    if lock_encoding == "legacy_hls_2bit":
        logical_bit = int(lock_metadata.get("logical_bit", 0))
        reserved_bits = tuple(
            int(bit) for bit in lock_metadata.get("reserved_zero_bits", ())
        )
        invalid_reserved = tuple(bit for bit in reserved_bits if raw_lock & (1 << bit))
        if invalid_reserved:
            _fail(
                f"{feature_root}.exclusive_access_restrictions",
                f"legacy two-bit AxLOCK={raw_lock:#b} sets reserved-zero bits {invalid_reserved!r}",
                [*signals, channel["fields"]["lock"]],
                snapshot,
            )
        lock = (raw_lock >> logical_bit) & 1
    else:
        lock = int(bool(raw_lock))
    if lock:
        if group.get("capabilities", {}).get("exclusive_access") is False:
            _fail(
                f"{feature_root}.exclusive_access_restrictions",
                "exclusive access is disabled by the interface contract",
                [*signals, channel["fields"]["lock"]],
                snapshot,
            )
        total_bytes = beats * bytes_per_beat
        if (
            beats > 16
            or total_bytes > 128
            or total_bytes & (total_bytes - 1)
            or address % total_bytes
        ):
            _fail(
                f"{feature_root}.exclusive_access_restrictions",
                "exclusive access requires at most 16 beats, a power-of-two total of at most 128 bytes, and total-size alignment",
                [*signals, channel["fields"]["lock"]],
                snapshot,
            )
    descriptor = {
        "addr": address,
        "len": length,
        "size": size,
        "burst": burst,
    }
    if axi_burst_crosses_4k(descriptor):
        windows = axi_transfer_windows(descriptor)
        _fail(
            f"{feature_root}.no_4k_boundary_crossing",
            f"accepted burst spans descriptor windows {windows!r}",
            signals,
            snapshot,
        )
    return {
        "addr": address,
        "len": length,
        "size": size,
        "burst": burst,
        "id": _field(snapshot, channel, "id"),
        "lock": lock,
        "cache": _field(snapshot, channel, "cache"),
        "prot": _field(snapshot, channel, "prot"),
        "region": _field(snapshot, channel, "region"),
    }


def _beat_address(descriptor: Mapping[str, int], beat: int) -> int:
    return axi_transfer_windows(descriptor)[beat][0]


def _check_write_pair(
    group: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    descriptor: Mapping[str, int],
    beats: list[dict[str, int]],
) -> None:
    root = f"protocol.{_safe(group['name'])}"
    expected = int(descriptor["len"]) + 1
    if len(beats) != expected:
        signals = list(group["channels"]["write_address"]["fields"].values()) + list(
            group["channels"]["write_data"]["fields"].values()
        )
        _fail(
            f"{root}.write_last_matches_length",
            f"AWLEN expects {expected} W beats but WLAST closed {len(beats)}",
            signals,
            snapshot,
        )
    w = group["channels"]["write_data"]
    strobe_width = w.get("widths", {}).get("strb")
    observed_widths = getattr(snapshot, "widths", {})
    strobe_signal = w.get("fields", {}).get("strb")
    if not isinstance(strobe_width, int) and strobe_signal:
        strobe_width = observed_widths.get(strobe_signal)
    bus_bytes = (
        int(strobe_width)
        if isinstance(strobe_width, int)
        else _data_bytes(group, "write_data", snapshot)
    )
    if bus_bytes is None:
        return
    windows = axi_transfer_windows(descriptor)
    for index, beat in enumerate(beats):
        allowed = axi_lane_mask(windows[index], bus_bytes)
        strobe = int(beat["strb"])
        if strobe & ~allowed:
            _fail(
                f"{root}.write_strobe_within_active_lanes",
                f"beat {index} WSTRB={strobe:#x} enables lanes outside allowed mask {allowed:#x}",
                [w["fields"]["strb"]],
                snapshot,
            )


def _matching_index(
    items: list[dict[str, Any]], identifier: int, has_id: bool
) -> int | None:
    for index, item in enumerate(items):
        if not has_id or int(item.get("id", 0)) == identifier:
            return index
    return None


def check_axi4(
    snapshot: Mapping[str, Any],
    group: Mapping[str, Any],
    state: MutableMapping[str, Any],
) -> None:
    channels = group["channels"]
    root = f"protocol.{_safe(group['name'])}"
    aw = channels.get("write_address")
    w = channels.get("write_data")
    b = channels.get("write_response")
    ar = channels.get("read_address")
    r = channels.get("read_data")
    pending_b: list[dict[str, Any]] = state.setdefault("pending_b", [])
    reads: list[dict[str, Any]] = state.setdefault("reads", [])

    # Responses may depend only on transfers completed on earlier active edges.
    if b and _presented(snapshot, b):
        response = _field(snapshot, b, "resp")
        bid = _field(snapshot, b, "id")
        index = _matching_index(pending_b, bid, "id" in b["fields"])
        if index is None:
            feature = (
                f"{root}.response_id_matches_request"
                if pending_b and "id" in b["fields"]
                else f"{root}.response_after_request"
            )
            _fail(
                feature,
                (
                    f"BID={bid} does not match a pending write response"
                    if pending_b
                    else "BVALID was presented before a completed AW plus WLAST transaction"
                ),
                [b["valid"], *b["fields"].values()],
                snapshot,
            )
        if response == 1 and not pending_b[index].get("lock"):
            _fail(
                f"{root}.exclusive_response_consistency",
                "EXOKAY write response was returned for a non-exclusive write",
                [b["fields"]["resp"]],
                snapshot,
            )
        if _transfer(snapshot, b):
            pending_b.pop(index)
    if r and _presented(snapshot, r):
        response = _field(snapshot, r, "resp")
        rid = _field(snapshot, r, "id")
        index = _matching_index(reads, rid, "id" in r["fields"])
        if index is None:
            feature = (
                f"{root}.response_id_matches_request"
                if reads and "id" in r["fields"]
                else f"{root}.response_after_request"
            )
            _fail(
                feature,
                (
                    f"RID={rid} does not match a pending read request"
                    if reads
                    else "RVALID was presented without an earlier matching AR transfer"
                ),
                [r["valid"], *r["fields"].values()],
                snapshot,
            )
        if response == 1 and not reads[index].get("lock"):
            _fail(
                f"{root}.exclusive_response_consistency",
                "EXOKAY read response was returned for a non-exclusive read",
                [r["fields"]["resp"]],
                snapshot,
            )
        if _transfer(snapshot, r):
            request = reads[index]
            expected_last = int(request["remaining"]) == 1
            actual_last = bool(_field(snapshot, r, "last"))
            if actual_last != expected_last:
                _fail(
                    f"{root}.read_last_matches_length",
                    f"RLAST={int(actual_last)} with {request['remaining']} beats remaining",
                    [r["fields"]["last"]],
                    snapshot,
                )
            request["remaining"] = int(request["remaining"]) - 1
            if not request["remaining"]:
                if request.get("lock"):
                    state.setdefault("exclusive_reads", []).append(dict(request))
                reads.pop(index)

    if aw and _transfer(snapshot, aw):
        descriptor = _check_address("axi4", group, aw, snapshot)
        if descriptor.get("lock"):
            exclusive_reads = state.setdefault("exclusive_reads", [])
            comparable = (
                "id",
                "addr",
                "len",
                "size",
                "burst",
                "lock",
                "cache",
                "prot",
                "region",
            )
            match = next(
                (
                    index
                    for index, read in enumerate(exclusive_reads)
                    if all(
                        int(read.get(key, 0)) == int(descriptor.get(key, 0))
                        for key in comparable
                    )
                ),
                None,
            )
            if match is None:
                _fail(
                    f"{root}.exclusive_access_restrictions",
                    "exclusive write did not follow a completed matching exclusive read",
                    list(aw["fields"].values()),
                    snapshot,
                )
            exclusive_reads.pop(match)
        state.setdefault("aw", []).append(descriptor)
    if ar and _transfer(snapshot, ar):
        descriptor = _check_address("axi4", group, ar, snapshot)
        reads.append({**descriptor, "remaining": int(descriptor["len"]) + 1})
    if w and _transfer(snapshot, w):
        current: list[dict[str, int]] = state.setdefault("w_current", [])
        current.append(
            {
                "strb": _field(snapshot, w, "strb"),
                "last": _field(snapshot, w, "last"),
            }
        )
        pending_aw = state.setdefault("aw", [])
        if (
            pending_aw
            and len(current) >= int(pending_aw[0]["len"]) + 1
            and not current[-1]["last"]
        ):
            _fail(
                f"{root}.write_last_matches_length",
                "WLAST was not asserted on the AWLEN-defined final beat",
                [w["fields"]["last"]],
                snapshot,
            )
        if current[-1]["last"]:
            state.setdefault("w_bursts", []).append(list(current))
            current.clear()
    pending_aw = state.setdefault("aw", [])
    w_bursts = state.setdefault("w_bursts", [])
    while pending_aw and w_bursts:
        descriptor = pending_aw.pop(0)
        beats = w_bursts.pop(0)
        _check_write_pair(group, snapshot, descriptor, beats)
        pending_b.append(
            {"id": descriptor.get("id", 0), "lock": descriptor.get("lock", 0)}
        )
