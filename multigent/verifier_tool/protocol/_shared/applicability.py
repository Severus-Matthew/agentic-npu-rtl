"""Applicability annotations shared by protocol coverpoints."""

from __future__ import annotations

from typing import Any, Mapping


def diagnostic_bin(bin_spec: Mapping[str, Any], basis: str) -> dict[str, Any]:
    return {
        **dict(bin_spec),
        "required": False,
        "applicability": {"status": "inapplicable", "basis": basis},
    }


def capability_bins(value: Any) -> set[str] | None:
    if isinstance(value, str):
        return {value}
    if isinstance(value, (list, tuple, set)) and all(
        isinstance(item, str) for item in value
    ):
        return set(map(str, value))
    return None


def restrict_to_capability_bins(
    item: dict[str, Any], allowed: set[str] | None, basis: str
) -> None:
    if allowed is None:
        return
    item["bins"] = [
        (
            bin_spec
            if str(bin_spec["name"]) in allowed
            else diagnostic_bin(bin_spec, basis)
        )
        for bin_spec in item["bins"]
    ]


def apply_memory_group_applicability(template, item, capabilities, prefix):
    if template == f"{prefix}_outstanding_depth":
        depth = capabilities.get("max_outstanding")
        if isinstance(depth, int) and not isinstance(depth, bool) and depth <= 1:
            restrict_to_capability_bins(
                item, {"one"}, "protocol_capability.max_outstanding=1"
            )
    if template == f"{prefix}_write_channel_order":
        restrict_to_capability_bins(
            item,
            capability_bins(capabilities.get("write_order_bins")),
            "protocol_capability.write_order_bins",
        )
