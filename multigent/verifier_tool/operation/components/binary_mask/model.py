"""Binary keep-or-zero masking for concrete and symbolic values."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._shared.primitive_profile import Operand, PrimitiveProfile
from ...errors import CanonicalOperationError

if TYPE_CHECKING:
    import z3


def mask_value(value: int, keep: int) -> int:
    """Preserve the value when keep is one and return zero when it is zero."""
    if keep not in {0, 1}:
        raise CanonicalOperationError("binary_keep mask accepts only 0 and 1")
    return int(value) if keep else 0


def symbolic_mask(value: z3.ArithRef, keep: z3.ArithRef) -> z3.ArithRef:
    """Apply a keep bit whose legal domain is bound by the caller."""
    import z3

    return z3.If(keep == 1, value, 0)


PROFILE = PrimitiveProfile(
    "binary_mask",
    (
        Operand("value", "input_values"),
        Operand("keep", "mask_values", ((0, "keep_zero"), (1, "keep_one")), required_encoding=(1, False)),
    ),
    "result", lambda values, _spec: mask_value(*values),
)
