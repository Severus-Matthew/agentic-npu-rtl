"""Read lifecycle status from role-bound simulator signals."""

from __future__ import annotations

from typing import Any, Mapping

from ..._shared.drive import LifecycleDriveError


def assert_lifecycle_status(
    dut: Any, bindings: Mapping[str, Any], **expected: int
) -> None:
    for role, value in expected.items():
        names = list(bindings.get(role, []))
        if len(names) != 1:
            raise LifecycleDriveError(f"status role {role!r} is not uniquely bound")
        observed = int(getattr(dut, str(names[0])).value)
        if observed != int(value):
            raise LifecycleDriveError(
                f"lifecycle status mismatch role={role} expected={value} observed={observed} signal={names[0]}"
            )
