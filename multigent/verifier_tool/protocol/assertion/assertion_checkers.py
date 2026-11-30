"""Stable checker imports and shared protocol finalization."""

from __future__ import annotations

from typing import Any, Mapping, MutableMapping

from ..components.axi4 import assertion as axi4
from ..components.axi4_lite import assertion as axi4_lite
from ..components.axi4_stream import assertion as axi4_stream
from .._shared.widths import check_signal_widths
from ..components.axi4.assertion import check_axi4
from ..components.axi4_lite.assertion import check_axi4_lite
from ..components.axi4_stream.assertion import check_axi4_stream
from ..components.ready_valid.assertion import (
    check_event_correlations, check_stall_stability, check_transaction_accounting, check_valid_low_during_reset,
)


_STANDARD_COMPONENTS = {"axi4": axi4, "axi4_lite": axi4_lite, "axi4_stream": axi4_stream}


def check_standard_signal_widths(
    snapshot: Mapping[str, Any], group: Mapping[str, Any], state: MutableMapping[str, Any]
) -> None:
    component = _STANDARD_COMPONENTS.get(str(group["profile"]))
    check_widths = component.check_signal_widths if component else check_signal_widths
    check_widths(snapshot, group, state)


def finalize_protocol_checker_state(
    plan: Mapping[str, Any], state: MutableMapping[str, Any]
) -> None:
    """Reject a finite test that exits with undisposed protocol work."""

    pending: list[str] = []
    stalls = state.get("stalls", {})
    if stalls:
        pending.append(f"stalled_presentations={sorted(stalls)}")
    accounting = {
        feature: int(item.get("outstanding", 0))
        for feature, item in state.get("transaction_accounting", {}).items()
        if int(item.get("outstanding", 0))
    }
    if accounting:
        pending.append(f"contract_transactions={accounting!r}")
    unresolved_relations = {
        feature: list(item.get("pending", ()))
        for feature, item in state.get("event_correlations", {}).items()
        if item.get("pending")
        and any(
            relation.get("feature_id") == feature
            and relation.get("require_effect_before_test_end")
            for relation in plan.get("event_correlations", [])
        )
    }
    if unresolved_relations:
        pending.append(f"protocol_event_relations={unresolved_relations!r}")
    for group in plan.get("standard_groups", []):
        name = str(group["name"])
        profile = str(group["profile"])
        current = state.get("groups", {}).get(name, {})
        component = _STANDARD_COMPONENTS.get(profile, axi4_stream)
        values = {
            key: current.get(key)
            for key in component.PENDING_STATE_KEYS
            if current.get(key)
        }
        if values:
            pending.append(f"{name}={values!r}")
    if pending:
        raise AssertionError(
            "feature=runtime.protocol_finalization; finite test ended with pending "
            + "; ".join(pending)
        )


__all__ = [
    "check_axi4",
    "check_axi4_lite",
    "check_axi4_stream",
    "check_stall_stability",
    "check_event_correlations",
    "check_transaction_accounting",
    "check_standard_signal_widths",
    "check_valid_low_during_reset",
    "finalize_protocol_checker_state",
]
