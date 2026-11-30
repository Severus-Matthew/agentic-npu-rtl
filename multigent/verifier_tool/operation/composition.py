"""Compose contract-bound scalar stages on a canonical MatMul output element."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Mapping, NamedTuple, Sequence

from .errors import CanonicalOperationError
from .integer_arithmetic import wrap_integer
from .components.affine_quantize import affine_quantize
from .components.bias_add import add_bias
from .components.relu import apply_relu


if TYPE_CHECKING:
    import z3


class PostOperationTrace(NamedTuple):
    value: int
    bias_excursion: bool
    pre_activation: int
    quantization: dict[str, Any] | None
    formula_stages: dict[str, dict[str, int]]


def apply_post_operations(
    value: int,
    *,
    bias: int,
    accumulator_dtype: Mapping[str, Any],
    stages: Mapping[str, Any],
    stage_order: Sequence[str],
    bias_conversion: str,
    result_dtype: Mapping[str, Any] | None,
) -> PostOperationTrace:
    """Execute the compiled stage order and retain evidence at each relevant boundary."""
    pre_activation = value
    bias_excursion = False
    quantization = None
    formula_stages = {}

    for name in stage_order:
        stage = stages[name]
        kind = stage.get("kind")
        if kind == "bias_add":
            value, bias_excursion = add_bias(
                value, bias, accumulator_dtype, bias_conversion
            )
        elif kind == "wrap":
            value = wrap_integer(value, accumulator_dtype)
        elif kind == "relu":
            pre_activation = value
            value = apply_relu(value)
        elif kind == "affine_quantize":
            if result_dtype is None:
                raise CanonicalOperationError(
                    "affine_quantize requires a resolved result data type"
                )
            if str(stage.get("data_type", "")) != str(result_dtype.get("name", "")):
                raise CanonicalOperationError(
                    "affine_quantize data_type disagrees with result data type"
                )
            value, quantization = affine_quantize(value, stage, result_dtype)
        elif kind == "llm_defined":
            from ..pool.operation_metadata.formula import evaluate_formula

            stage_input = value
            value = evaluate_formula(str(stage["formula"]), value)
            formula_stages[str(name)] = {"input": stage_input, "output": value}

    return PostOperationTrace(
        value, bias_excursion, pre_activation, quantization, formula_stages
    )


def symbolic_post_operations(
    value: z3.ArithRef,
    *,
    bias: z3.ArithRef | int,
    accumulator_dtype: Mapping[str, Any],
    stages: Mapping[str, Any],
    stage_order: Sequence[str],
    bias_conversion: str,
    resolve_dtype: Callable[[str], Mapping[str, Any]],
) -> tuple[dict[str, tuple[z3.ArithRef, z3.ArithRef]], tuple[z3.BoolRef, ...]]:
    """Compose independent symbolic stages and expose their input/output boundaries."""
    from .symbolic_arithmetic import symbolic_wrap
    from .components.affine_quantize import symbolic_affine_quantize
    from .components.bias_add import symbolic_bias_add
    from .components.relu import symbolic_relu
    from ..pool.operation_metadata.formula import (
        FormulaError,
        compile_formula_expression,
    )

    trace = {}
    constraints = []
    for name in stage_order:
        stage = stages[name]
        kind = stage.get("kind")
        stage_input = value
        if kind == "bias_add":
            try:
                value = symbolic_bias_add(
                    value, bias, accumulator_dtype, bias_conversion
                )
            except CanonicalOperationError as exc:
                raise CanonicalOperationError(
                    f"cannot symbolically compile bias conversion {bias_conversion!r}"
                ) from exc
        elif kind == "wrap":
            value = symbolic_wrap(value, resolve_dtype(str(stage["data_type"])))
        elif kind == "relu":
            value = symbolic_relu(value)
        elif kind == "affine_quantize":
            value = symbolic_affine_quantize(
                value, stage, resolve_dtype(str(stage["data_type"]))
            )
        elif kind == "llm_defined":
            try:
                value, guards = compile_formula_expression(str(stage["formula"]), value)
            except FormulaError as exc:
                raise CanonicalOperationError(
                    f"formula stage {name!r} no longer compiles: {exc}"
                ) from exc
            constraints.extend(guards)
        trace[name] = (stage_input, value)
    return trace, tuple(constraints)
