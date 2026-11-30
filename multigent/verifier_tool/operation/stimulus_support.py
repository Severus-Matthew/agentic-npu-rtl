"""Common canonical stimulus diagnostics and integer constraints."""

from __future__ import annotations

from math import prod
from typing import Any, Mapping, Protocol

import z3

from .symbolic_arithmetic import symbolic_wrap as _z3_wrap


_ERROR_CODES = {
    "unreachable",
    "metadata_missing",
    "unsupported_known_feature",
    "generation_inconclusive",
    "llm_extension_required",
}

_MAX_CANONICAL_ELEMENTS_PER_CASE = 1_000_000


class CanonicalStimulusGenerationError(ValueError):
    """A target bin cannot be generated safely from canonical metadata."""

    def __init__(
        self,
        code: str,
        reason: str,
        *,
        operation_name: str = "",
        concept: str = "",
        bin_name: str = "",
    ) -> None:
        if code not in _ERROR_CODES:
            raise ValueError(f"Unknown canonical stimulus error code {code!r}")
        self.code = code
        self.reason = reason
        self.operation_name = operation_name
        self.concept = concept
        self.bin_name = bin_name
        super().__init__(
            f"{code}: operation={operation_name!r} concept={concept!r} "
            f"bin={bin_name!r}: {reason}"
        )

    def as_dict(self) -> dict[str, str]:
        return {
            "operation_name": self.operation_name,
            "concept": self.concept,
            "bin_name": self.bin_name,
            "code": self.code,
            "reason": self.reason,
        }


class StimulusModel(Protocol):
    @property
    def operation(self) -> Mapping[str, Any]: ...

    @property
    def operation_name(self) -> str: ...

    @property
    def dimensions(self) -> Mapping[str, int]: ...


def _generation_error(
    model_or_operation: StimulusModel | Mapping[str, Any],
    code: str,
    reason: str,
    *,
    concept: str = "",
    bin_name: str = "",
) -> CanonicalStimulusGenerationError:
    operation = (
        model_or_operation
        if isinstance(model_or_operation, Mapping)
        else model_or_operation.operation
    )
    return CanonicalStimulusGenerationError(
        code,
        reason,
        operation_name=str(operation.get("operation_name", "")),
        concept=concept,
        bin_name=bin_name,
    )


def _shape(
    binding: Mapping[str, Any], dimensions: Mapping[str, int]
) -> tuple[int, ...]:
    names = list(map(str, binding.get("dimensions", [])))
    missing = [name for name in names if not isinstance(dimensions.get(name), int)]
    if missing:
        raise ValueError(f"unresolved dimensions {missing}")
    shape = tuple(int(dimensions[name]) for name in names)
    if any(size <= 0 for size in shape):
        raise ValueError(f"dimensions must be positive, got {shape}")
    return shape


def _base_stimulus(
    model: StimulusModel,
) -> dict[str, list[int]]:
    return {
        str(binding["data_object"]): [0] * prod(_shape(binding, model.dimensions))
        for binding in model.operation.get("inputs", [])
    }


def _z3_predicate(value: z3.ArithRef, predicate: Mapping[str, Any]) -> z3.BoolRef:
    op = str(predicate.get("op", ""))
    args = list(predicate.get("args", []))
    if op == "eq" and len(args) == 1:
        return value == args[0]
    if op == "neq" and len(args) == 1:
        return value != args[0]
    if op == "lt" and len(args) == 1:
        return value < args[0]
    if op == "lte" and len(args) == 1:
        return value <= args[0]
    if op == "gt" and len(args) == 1:
        return value > args[0]
    if op == "gte" and len(args) == 1:
        return value >= args[0]
    if op == "between" and len(args) == 2:
        return z3.And(value >= args[0], value <= args[1])
    if op == "one_of" and args:
        return z3.Or(*[value == item for item in args])
    if op == "mod_eq" and len(args) == 2 and int(args[0]) > 0:
        return value % int(args[0]) == int(args[1])
    if op == "mod_ne" and len(args) == 2 and int(args[0]) > 0:
        return value % int(args[0]) != int(args[1])
    if op == "truthy" and not args:
        return value != 0
    if op == "falsy" and not args:
        return value == 0
    raise ValueError(
        f"unsupported formula-stage coverage predicate {dict(predicate)!r}"
    )


# Compatibility export for existing stimulus helpers.
__all__ = ["CanonicalStimulusGenerationError", "StimulusModel", "_z3_wrap"]
