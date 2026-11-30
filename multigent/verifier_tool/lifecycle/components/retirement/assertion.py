"""Track logical retirement on output streams and memory-write responses."""

from collections.abc import Callable, MutableMapping
from typing import Any, Mapping

from ..._shared.snapshot import _fail, _read, _transfer


def check_retirement(
    snapshot: Mapping[str, Any], operation: Mapping[str, Any],
    current: MutableMapping[str, Any], *, root: str, enabled: Callable[[str], bool],
) -> tuple[bool, bool]:
    retirement_activity = False
    for retirement in operation.get("retirements", []):
        count_mode = retirement.get("count_mode")
        if count_mode not in {
            "accepted_data_beats_after_all_write_responses",
            "accepted_data_bytes_after_all_write_responses",
        }:
            continue
        if _transfer(snapshot, retirement.get("request_signals", {})):
            retirement_activity = True
            current["outstanding_write_requests"] = int(
                current.get("outstanding_write_requests", 0)
            ) + 1
        if _transfer(snapshot, retirement.get("data_signals", {})):
            retirement_activity = True
            increment = 1
            if count_mode == "accepted_data_bytes_after_all_write_responses":
                strobe_name = str(retirement.get("data_signals", {}).get("strobe", ""))
                increment = _read(snapshot, strobe_name).bit_count()
            current["retirement_count"] = int(current["retirement_count"]) + increment
            expected_count = retirement.get("expected_count")
            if isinstance(expected_count, int) and current["retirement_count"] > expected_count:
                if enabled("completion_matches_final_output"):
                    _fail(
                        f"{root}.completion_matches_final_output",
                        f"retirement count exceeded {expected_count}",
                    )
    final_transfer = False
    for retirement in operation.get("retirements", []):
        signals = retirement.get("signals", {})
        if not {"valid", "ready"} <= set(signals) or not all(
            str(signals.get(role, "")) for role in ("valid", "ready")
        ):
            continue
        if not _transfer(snapshot, signals):
            continue
        if retirement.get("count_mode") in {
            "accepted_data_beats_after_all_write_responses",
            "accepted_data_bytes_after_all_write_responses",
        }:
            current["outstanding_write_requests"] = max(
                0, int(current.get("outstanding_write_requests", 0)) - 1
            )
            expected_count = retirement.get("expected_count")
            response_signal = str(retirement.get("response_signal", ""))
            if response_signal and _read(snapshot, response_signal) != 0:
                continue
            final_transfer |= (
                isinstance(expected_count, int)
                and current["retirement_count"] == expected_count
                and current["outstanding_write_requests"] == 0
            )
            continue
        current["retirement_count"] = int(current.get("retirement_count", 0)) + 1
        expected_count = retirement.get("expected_count")
        if isinstance(expected_count, int) and current["retirement_count"] > expected_count:
            if enabled("completion_matches_final_output"):
                _fail(
                    f"{root}.completion_matches_final_output",
                    f"retirement count exceeded {expected_count}",
                )
        if "last" in signals:
            last = bool(_read(snapshot, str(signals["last"])))
            if last and isinstance(expected_count, int) and current["retirement_count"] != expected_count:
                if enabled("completion_matches_final_output"):
                    _fail(
                        f"{root}.completion_matches_final_output",
                        f"LAST retired element {current['retirement_count']} of {expected_count}",
                    )
            final_transfer |= last
        elif isinstance(expected_count, int):
            final_transfer |= current["retirement_count"] == expected_count
    return retirement_activity, final_transfer
