"""ReLU math and coverage of the value entering that stage."""

from ..._shared.primitive_profile import Operand, PrimitiveProfile

INPUT_BINS = (
    ("negative_region", "negative", -1),
    ("zero_region", "zero", 0),
    ("positive_region", "positive", 1),
)


def apply_relu(value: int) -> int:
    return max(0, value)


def symbolic_relu(value):
    """Apply the same clamp to a solver expression."""
    import z3

    return z3.If(value < 0, 0, value)


def input_region(value: int) -> str:
    sign = (value > 0) - (value < 0)
    return next(region for _, region, target in INPUT_BINS if target == sign)


def symbolic_input_bin(value, bin_name: str):
    """Constrain the supplied activation input for a canonical ReLU bin."""
    if bin_name == "negative_region":
        return value < 0
    if bin_name == "zero_region":
        return value == 0
    if bin_name == "positive_region":
        return value > 0
    raise ValueError(f"Unknown ReLU input bin {bin_name!r}")


PROFILE = PrimitiveProfile(
    "relu", (Operand("activation_input", "activation", tuple((sign, name) for name, _, sign in INPUT_BINS)),),
    "activation_output", lambda values, _spec: apply_relu(values[0]),
    aliases=("rectified_linear",),
)
