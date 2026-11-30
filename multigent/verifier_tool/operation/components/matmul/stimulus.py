"""Canonical and formula-targeted stimulus for dense MatMul."""

from __future__ import annotations

from dataclasses import dataclass
from math import prod
from typing import Any, Callable, Mapping, NamedTuple, Sequence

import z3

from ....pool.operation_metadata.formula import (
    FormulaError,
    compile_formula,
)
from ... import reduction_coverage as accumulation
from ...errors import CanonicalOperationError
from ...integer_arithmetic import integer_bounds as _integer_bounds
from ...job import CanonicalOperationJob, _binding_by_role, _dtype
from .. import bias_add, relu
from ...stimulus_support import (
    CanonicalStimulusGenerationError,
    _MAX_CANONICAL_ELEMENTS_PER_CASE,
    _base_stimulus,
    _generation_error,
    _shape,
    _z3_predicate,
)
from ...composition import symbolic_post_operations
from ..dot_product import product_terms
from .model import integer_matrix_multiply_events, symbolic_matrix_element


@dataclass(frozen=True)
class MatMulModel:
    operation: Mapping[str, Any]
    operation_name: str
    dimensions: Mapping[str, int]
    left: Mapping[str, Any]
    right: Mapping[str, Any]
    result: Mapping[str, Any]
    bias: Mapping[str, Any] | None
    accumulator_dtype: Mapping[str, Any]
    post_operations: Mapping[str, Mapping[str, Any]]
    resolved_stage_order: tuple[str, ...]
    m: int
    n: int
    k: int


def build_model(operation: Mapping[str, Any]) -> MatMulModel:
    profile = operation.get("arithmetic", {}).get("classifier_profile")
    if profile != "integer_matrix_multiply":
        raise _generation_error(
            operation,
            "llm_extension_required",
            f"classifier profile {profile!r} has no code-owned stimulus generator",
        )
    try:
        left = _binding_by_role(operation, "left_operand_matrix")
        right = _binding_by_role(operation, "right_operand_matrix")
        result = _binding_by_role(operation, "result_matrix")
        dimensions = {
            str(name): int(value)
            for name, value in operation.get("dimensions", {}).items()
            if isinstance(value, int) and not isinstance(value, bool)
        }
        left_shape = _shape(left, dimensions)
        right_shape = _shape(right, dimensions)
        result_shape = _shape(result, dimensions)
        accumulator_dtype = _dtype(
            operation,
            str(operation.get("arithmetic", {}).get("accumulator_data_type", "")),
        )
    except (CanonicalOperationError, KeyError, TypeError, ValueError) as exc:
        raise _generation_error(
            operation, "metadata_missing", f"incomplete GEMM metadata: {exc}"
        ) from exc
    if len(left_shape) != 2 or len(right_shape) != 2 or len(result_shape) != 2:
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "the code-owned generator currently supports rank-2 GEMM only",
        )
    m, k = left_shape
    if right_shape[0] != k:
        raise _generation_error(
            operation, "metadata_missing", "GEMM reduction dimensions do not match"
        )
    n = right_shape[1]
    if result_shape != (m, n):
        raise _generation_error(
            operation, "metadata_missing", "GEMM result shape does not match A x B"
        )
    if (
        sum(map(prod, (left_shape, right_shape, result_shape)))
        > _MAX_CANONICAL_ELEMENTS_PER_CASE
    ):
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "canonical tensor size exceeds the bounded in-memory generator limit",
        )

    post_operations = dict(operation.get("arithmetic", {}).get("post_operations", {}))
    resolved_stage_order = tuple(
        operation.get("arithmetic", {}).get("resolved_stage_order", ())
    )
    if set(resolved_stage_order) != set(post_operations):
        raise _generation_error(
            operation,
            "metadata_missing",
            "resolved_stage_order does not match the declared post_operations stages",
        )
    post_kinds = [
        str(post_operations[name].get("kind", "")) for name in resolved_stage_order
    ]
    unsupported = sorted(
        {
            kind
            for kind in post_kinds
            if kind
            not in {
                "bias_add",
                "wrap",
                "relu",
                "affine_quantize",
                "llm_defined",
            }
        }
    )
    if unsupported:
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            f"unsupported post operations {unsupported}",
        )
    # llm_defined is exempt from the at-most-once rule: unlike bias_add/wrap/
    # relu/affine_quantize (each singular by construction), a contract may declare several
    # distinct llm_defined stages, disambiguated by stage name and formula.
    fixed_kinds = [kind for kind in post_kinds if kind != "llm_defined"]
    if len(fixed_kinds) != len(set(fixed_kinds)):
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            "post operations must declare each of "
            "bias_add/wrap/relu/affine_quantize at most once",
        )
    for name in resolved_stage_order:
        stage = post_operations[name]
        if stage.get("kind") != "llm_defined":
            continue
        try:
            compile_formula(str(stage.get("formula", "")))
        except FormulaError as exc:
            raise _generation_error(
                operation,
                "unsupported_known_feature",
                f"post-operation {name!r}: {exc}",
            ) from exc
    bias_operations = [
        post_operations[name]
        for name in resolved_stage_order
        if post_operations[name].get("kind") == "bias_add"
    ]
    bias: Mapping[str, Any] | None = None
    if bias_operations:
        if len(bias_operations) != 1:
            raise _generation_error(
                operation, "metadata_missing", "GEMM needs at most one bias_add mapping"
            )
        object_name = str(bias_operations[0].get("data_object", ""))
        matches = [
            item
            for item in operation.get("inputs", [])
            if str(item.get("data_object", "")) == object_name
        ]
        if len(matches) != 1:
            raise _generation_error(
                operation,
                "metadata_missing",
                f"bias_add data object {object_name!r} is not uniquely bound",
            )
        bias = matches[0]
        if _shape(bias, dimensions) != (n,):
            raise _generation_error(
                operation,
                "unsupported_known_feature",
                "the code-owned GEMM generator supports per-output-column bias only",
            )
    try:
        for binding in (left, right, result, *([] if bias is None else [bias])):
            width = int(binding["data_type"]["width_bits"])
            if width <= 0 or not isinstance(binding["data_type"].get("signed"), bool):
                raise ValueError(f"invalid data type on {binding.get('data_object')!r}")
        _integer_bounds(accumulator_dtype)
    except (KeyError, TypeError, ValueError) as exc:
        raise _generation_error(
            operation, "metadata_missing", f"invalid integer data type metadata: {exc}"
        ) from exc
    known_input_names = {
        str(left["data_object"]),
        str(right["data_object"]),
        *([] if bias is None else [str(bias["data_object"])]),
    }
    unknown_inputs = sorted(
        str(item.get("data_object", ""))
        for item in operation.get("inputs", [])
        if str(item.get("data_object", "")) not in known_input_names
    )
    unknown_outputs = sorted(
        str(item.get("data_object", ""))
        for item in operation.get("outputs", [])
        if str(item.get("data_object", "")) != str(result["data_object"])
    )
    if unknown_inputs or unknown_outputs:
        raise _generation_error(
            operation,
            "unsupported_known_feature",
            f"unmodeled operation objects inputs={unknown_inputs}, outputs={unknown_outputs}",
        )
    return MatMulModel(
        operation=operation,
        operation_name=str(operation["operation_name"]),
        dimensions=dimensions,
        left=left,
        right=right,
        result=result,
        bias=bias,
        accumulator_dtype=accumulator_dtype,
        post_operations=post_operations,
        resolved_stage_order=resolved_stage_order,
        m=m,
        n=n,
        k=k,
    )


def _dot_bounds(model: MatMulModel) -> tuple[int, int]:
    left_bounds = _integer_bounds(model.left["data_type"])
    right_bounds = _integer_bounds(model.right["data_type"])
    products = [left * right for left in left_bounds for right in right_bounds]
    return model.k * min(products), model.k * max(products)


def _reduction_query(
    model: MatMulModel, target: int, *, bias: bool
) -> tuple[list[int], list[int], int | None] | None:
    """General SMT witness search: row 0 of A, column 0 of B[, bias] such
    that their *exact* (unwrapped) product-sum equals `target`.

    Replaces what used to be a GEMM-specific constructive search
    (distribute-a-sum-across-slots, then factor-pair-by-trial-division, then
    a hybrid fallback) with one general bounded-integer query. This stays
    exact-arithmetic-only, matching `_dot_bounds`'s own loose bound and the
    caller's existing contract: `target` is a *pre*-wrap/pre-relu witness
    value, used only to steer the search -- `reduction_conversion` and
    `bias_conversion` are never consulted here, because the boundary/
    overflow bins this feeds (e.g. `positive_overflow == accumulator_high +
    1`) are specifically about the raw value *before* any wrap is applied;
    the actual wrap/relu forward simulation and bin classification both
    happen afterward, in `evaluate_canonical_operation` /
    `classify_operation_job`, which is what really decides whether the
    generated stimulus counts as a witness for the requested bin (see
    `_case`). A future post-op `kind` needs a new rule in `targeted_stimulus`
    for *which* pre-image to aim for, never new search code here.
    """

    k = model.k
    a_low, a_high = _integer_bounds(model.left["data_type"])
    b_low, b_high = _integer_bounds(model.right["data_type"])
    if bias and model.bias is None:
        return None

    solver = z3.Solver()
    a_vars = [z3.Int(f"a_{i}") for i in range(k)]
    b_vars = [z3.Int(f"b_{i}") for i in range(k)]
    for var in a_vars:
        solver.add(var >= a_low)
        solver.add(var <= a_high)
    for var in b_vars:
        solver.add(var >= b_low)
        solver.add(var <= b_high)
    reduction_sum = z3.Sum(product_terms(a_vars, b_vars))

    bias_var = None
    if bias:
        bias_low, bias_high = _integer_bounds(model.bias["data_type"])
        bias_var = z3.Int("bias")
        solver.add(bias_var >= bias_low)
        solver.add(bias_var <= bias_high)
        solver.add(
            bias_add.symbolic_bias_add(
                reduction_sum, bias_var, model.accumulator_dtype, "exact"
            )
            == target
        )
    else:
        solver.add(reduction_sum == target)

    if solver.check() != z3.sat:
        return None
    witness = solver.model()

    left = [0] * (model.m * model.k)
    right = [0] * (model.k * model.n)
    for depth in range(k):
        left[depth] = witness.evaluate(a_vars[depth], model_completion=True).as_long()
        right[depth * model.n] = witness.evaluate(
            b_vars[depth], model_completion=True
        ).as_long()
    bias_value = (
        witness.evaluate(bias_var, model_completion=True).as_long() if bias else None
    )
    return left, right, bias_value


def _solve_dot(model: MatMulModel, target: int) -> tuple[list[int], list[int]] | None:
    result = _reduction_query(model, target, bias=False)
    if result is None:
        return None
    left, right, _ = result
    return left, right


def _solve_dot_with_bias(
    model: MatMulModel, target: int
) -> tuple[list[int], list[int], int] | None:
    result = _reduction_query(model, target, bias=True)
    if result is None:
        return None
    left, right, bias_value = result
    assert bias_value is not None
    return left, right, bias_value


def _raw_bounds(model: MatMulModel) -> tuple[int, int]:
    low, high = _dot_bounds(model)
    if model.bias is not None:
        bias_low, bias_high = _integer_bounds(model.bias["data_type"])
        low += bias_low
        high += bias_high
    return low, high


def _stimulus_for_dot(model: MatMulModel, target: int) -> dict[str, list[int]]:
    low, high = _dot_bounds(model)
    if target < low or target > high:
        raise _generation_error(
            model,
            "unreachable",
            f"reduction value {target} is outside legal dot-product range [{low}, {high}]",
        )
    dot = _solve_dot(model, target)
    if dot is None:
        raise _generation_error(
            model,
            "generation_inconclusive",
            f"reduction value {target} is within loose bounds but no constructive witness was found",
        )
    stimulus = _base_stimulus(model)
    stimulus[str(model.left["data_object"])] = dot[0]
    stimulus[str(model.right["data_object"])] = dot[1]
    return stimulus


def _stimulus_for_raw(model: MatMulModel, target: int) -> dict[str, list[int]]:
    raw_low, raw_high = _raw_bounds(model)
    if target < raw_low or target > raw_high:
        raise _generation_error(
            model,
            "unreachable",
            f"raw value {target} is outside legal contract range [{raw_low}, {raw_high}]",
        )
    if model.bias is None:
        dot = _solve_dot(model, target)
        if dot is not None:
            stimulus = _base_stimulus(model)
            stimulus[str(model.left["data_object"])] = dot[0]
            stimulus[str(model.right["data_object"])] = dot[1]
            return stimulus
    else:
        # Solve for A, B, and bias jointly in one query instead of looping
        # over a handful of guessed bias candidates -- Z3 finds any legal
        # combination, not just the ones a heuristic thought to try.
        solved = _solve_dot_with_bias(model, target)
        if solved is not None:
            left, right, bias_value = solved
            stimulus = _base_stimulus(model)
            stimulus[str(model.left["data_object"])] = left
            stimulus[str(model.right["data_object"])] = right
            stimulus[str(model.bias["data_object"])][0] = bias_value
            return stimulus
    raise _generation_error(
        model,
        "generation_inconclusive",
        f"raw value {target} is within loose numeric bounds but the deterministic constructor could not synthesize it",
    )


def _first_raw_stimulus(
    model: MatMulModel,
    targets: Sequence[int],
    *,
    concept: str,
    bin_name: str,
) -> dict[str, list[int]]:
    failures: list[CanonicalStimulusGenerationError] = []
    for target in targets:
        try:
            return _stimulus_for_raw(model, target)
        except CanonicalStimulusGenerationError as exc:
            failures.append(exc)
    code = (
        "unreachable"
        if failures and all(item.code == "unreachable" for item in failures)
        else "generation_inconclusive"
    )
    raise _generation_error(
        model,
        code,
        "; ".join(item.reason for item in failures) or "no candidate raw value",
        concept=concept,
        bin_name=bin_name,
    )


def targeted_stimulus(
    model: MatMulModel,
    concept: str,
    bin_name: str,
) -> dict[str, list[int]]:
    stimulus = _base_stimulus(model)
    if concept == "dimensions" and bin_name == "fixed_shape":
        return stimulus
    if concept == "operand_values":
        candidates = [model.left, model.right]
        desired: int | None = None
        if bin_name == "zero":
            return stimulus
        if bin_name == "positive":
            desired = 1
            candidates = [
                item
                for item in candidates
                if _integer_bounds(item["data_type"])[1] >= 1
            ]
        elif bin_name == "negative":
            desired = -1
            candidates = [
                item
                for item in candidates
                if _integer_bounds(item["data_type"])[0] <= -1
            ]
        elif bin_name == "minimum":
            desired = min(_integer_bounds(item["data_type"])[0] for item in candidates)
            candidates = [
                item
                for item in candidates
                if _integer_bounds(item["data_type"])[0] == desired
            ]
        elif bin_name == "maximum":
            desired = max(_integer_bounds(item["data_type"])[1] for item in candidates)
            candidates = [
                item
                for item in candidates
                if _integer_bounds(item["data_type"])[1] == desired
            ]
        if desired is not None and candidates:
            selected = candidates[0]
            stimulus[str(selected["data_object"])][0] = desired
            # Do not let an operand-class witness disappear behind an all-zero
            # counterpart.  Make the selected value participate in one real dot
            # product and choose the counterpart sign so signed minima/negative
            # values remain observable after an optional ReLU.
            counterpart = model.right if selected is model.left else model.left
            counterpart_low, counterpart_high = _integer_bounds(
                counterpart["data_type"]
            )
            preferred = -1 if desired < 0 else 1
            if not counterpart_low <= preferred <= counterpart_high:
                preferred = 1 if counterpart_low <= 1 <= counterpart_high else -1
            if not counterpart_low <= preferred <= counterpart_high:
                raise _generation_error(
                    model,
                    "generation_inconclusive",
                    "operand witness has no legal non-zero counterpart",
                    concept=concept,
                    bin_name=bin_name,
                )
            stimulus[str(counterpart["data_object"])][0] = preferred
            return stimulus
    if concept == "bias" and model.bias is not None:
        low, high = _integer_bounds(model.bias["data_type"])
        values = bias_add.coverage_targets(model.bias["data_type"])
        if bin_name in values and low <= values[bin_name] <= high:
            stimulus[str(model.bias["data_object"])][0] = values[bin_name]
            return stimulus
    accumulator_low, accumulator_high = _integer_bounds(model.accumulator_dtype)
    if concept == "accumulation":
        if bin_name == "ordinary":
            interior = [
                value
                for value in (1, -1, 0, accumulator_low + 1, accumulator_high - 1)
                if accumulator_low < value < accumulator_high
            ]
            failures = []
            for target in interior:
                try:
                    return _stimulus_for_dot(model, target)
                except CanonicalStimulusGenerationError as exc:
                    failures.append(exc)
            raise _generation_error(
                model,
                (
                    "unreachable"
                    if failures and all(item.code == "unreachable" for item in failures)
                    else "generation_inconclusive"
                ),
                "; ".join(item.reason for item in failures),
                concept=concept,
                bin_name=bin_name,
            )
        boundary_targets = accumulation.boundary_targets(
            accumulator_low, accumulator_high
        )
        if bin_name in boundary_targets:
            try:
                return _stimulus_for_dot(model, boundary_targets[bin_name])
            except CanonicalStimulusGenerationError as exc:
                raise _generation_error(
                    model,
                    exc.code,
                    exc.reason,
                    concept=concept,
                    bin_name=bin_name,
                ) from exc
    if concept == "activation" and any(
        name == bin_name for name, _, _ in relu.INPUT_BINS
    ):
        return _activation_stimulus(model, bin_name)
    if concept == "quantization":
        quantized_stages = [
            (index, model.post_operations[name])
            for index, name in enumerate(model.resolved_stage_order)
            if model.post_operations[name].get("kind") == "affine_quantize"
        ]
        if len(quantized_stages) != 1:
            raise _generation_error(
                model,
                "unsupported_known_feature",
                "quantization requires exactly one affine_quantize stage",
                concept=concept,
                bin_name=bin_name,
            )
        quantized_index, stage = quantized_stages[0]
        denominator = 1 << int(stage["scale_shift"])
        multiplier = int(stage["scale_multiplier"])
        zero_point = int(stage["zero_point"])
        low, high = _integer_bounds(model.result["data_type"])
        if bin_name in {"exact", "nonzero_zero_point"}:
            return _first_raw_stimulus(model, (0,), concept=concept, bin_name=bin_name)
        if bin_name == "rounded":
            if multiplier % denominator == 0:
                raise _generation_error(
                    model,
                    "unreachable",
                    "the fixed-point scale is integral, so rounding cannot occur",
                    concept=concept,
                    bin_name=bin_name,
                )
            return _first_raw_stimulus(
                model, (1, -1), concept=concept, bin_name=bin_name
            )
        if bin_name == "negative_saturation":
            if any(
                model.post_operations[name].get("kind") == "relu"
                for name in model.resolved_stage_order[:quantized_index]
            ):
                raise _generation_error(
                    model,
                    "unreachable",
                    "ReLU precedes quantization, so negative saturation is impossible",
                    concept=concept,
                    bin_name=bin_name,
                )
            magnitude = (
                (zero_point - low + 2) * denominator + multiplier - 1
            ) // multiplier
            return _first_raw_stimulus(
                model, (-magnitude,), concept=concept, bin_name=bin_name
            )
        if bin_name == "positive_saturation":
            target = (
                (high - zero_point + 2) * denominator + multiplier - 1
            ) // multiplier
            return _first_raw_stimulus(
                model, (target,), concept=concept, bin_name=bin_name
            )
    raise _generation_error(
        model,
        (
            "unreachable"
            if concept in {"bias", "activation", "quantization"}
            else "generation_inconclusive"
        ),
        "the requested class has no legal code-owned construction under this contract",
        concept=concept,
        bin_name=bin_name,
    )


def evaluate(model: MatMulModel, job: CanonicalOperationJob) -> dict[str, list[int]]:
    operation = model.operation
    a = job.inputs[str(model.left["data_object"])]
    b = job.inputs[str(model.right["data_object"])]
    bias = job.inputs[str(model.bias["data_object"])] if model.bias is not None else ()
    try:
        events = integer_matrix_multiply_events(
            a,
            b,
            bias,
            m=model.m,
            k=model.k,
            n=model.n,
            accumulator_dtype=model.accumulator_dtype,
            reduction_conversion=str(
                operation.get("arithmetic", {}).get("reduction_conversion", "exact")
            ),
            post_operations=model.post_operations,
            resolved_stage_order=model.resolved_stage_order,
            bias_conversion=str(
                operation.get("arithmetic", {}).get("bias_conversion", "exact")
            ),
            result_dtype=model.result["data_type"],
            result_conversion=operation.get("arithmetic", {})
            .get("result_data_type", {})
            .get("conversion", "exact"),
        )
    except CanonicalOperationError as exc:
        raise _generation_error(model, "unsupported_known_feature", str(exc)) from exc
    return {
        str(model.result["data_object"]): [event["result_value"] for event in events]
    }


class _StageQuery(NamedTuple):
    solver: z3.Solver
    left: list[z3.ArithRef]
    right: list[z3.ArithRef]
    bias: z3.ArithRef | None
    boundaries: dict[str, tuple[z3.ArithRef, z3.ArithRef]]


def _stage_query(model: MatMulModel, *, concept: str, bin_name: str) -> _StageQuery:
    operation = model.operation
    solver = z3.Solver()
    solver.set(timeout=10_000)
    a_low, a_high = _integer_bounds(model.left["data_type"])
    b_low, b_high = _integer_bounds(model.right["data_type"])
    a_vars = [z3.Int(f"formula_a_{index}") for index in range(model.k)]
    b_vars = [z3.Int(f"formula_b_{index}") for index in range(model.k)]
    for item in a_vars:
        solver.add(item >= a_low, item <= a_high)
    for item in b_vars:
        solver.add(item >= b_low, item <= b_high)

    arithmetic = operation.get("arithmetic", {})
    reduction_conversion = str(arithmetic.get("reduction_conversion", "exact"))
    try:
        value = symbolic_matrix_element(
            a_vars,
            b_vars,
            accumulator_dtype=model.accumulator_dtype,
            reduction_conversion=reduction_conversion,
            initial=int(arithmetic.get("accumulator_initialization", 0)),
        )
    except CanonicalOperationError as exc:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            f"cannot symbolically compile reduction conversion {reduction_conversion!r}",
            concept=concept,
            bin_name=bin_name,
        ) from exc

    stage_order = model.resolved_stage_order
    bias_var = None
    if any(model.post_operations[name]["kind"] == "bias_add" for name in stage_order):
        if model.bias is None:
            raise _generation_error(
                model, "metadata_missing", "bias_add has no canonical bias binding"
            )
        bias_low, bias_high = _integer_bounds(model.bias["data_type"])
        bias_var = z3.Int("formula_bias")
        solver.add(bias_var >= bias_low, bias_var <= bias_high)
    try:
        trace, guards = symbolic_post_operations(
            value,
            bias=bias_var if bias_var is not None else 0,
            accumulator_dtype=model.accumulator_dtype,
            stages=model.post_operations,
            stage_order=stage_order,
            bias_conversion=str(arithmetic.get("bias_conversion", "exact")),
            resolve_dtype=lambda name: _dtype(operation, name),
        )
    except CanonicalOperationError as exc:
        raise _generation_error(
            model,
            "unsupported_known_feature",
            str(exc),
            concept=concept,
            bin_name=bin_name,
        ) from exc
    solver.add(*guards)
    return _StageQuery(solver, a_vars, b_vars, bias_var, trace)


def _materialize_stage_witness(
    model: MatMulModel, query: _StageQuery
) -> dict[str, list[int]]:
    witness = query.solver.model()
    stimulus = _base_stimulus(model)
    left_values = stimulus[str(model.left["data_object"])]
    right_values = stimulus[str(model.right["data_object"])]
    for depth in range(model.k):
        left_values[depth] = witness.eval(
            query.left[depth], model_completion=True
        ).as_long()
        right_values[depth * model.n] = witness.eval(
            query.right[depth], model_completion=True
        ).as_long()
    if model.bias is not None and query.bias is not None:
        stimulus[str(model.bias["data_object"])][0] = witness.eval(
            query.bias, model_completion=True
        ).as_long()
    return stimulus


def _activation_stimulus(model: MatMulModel, bin_name: str) -> dict[str, list[int]]:
    stage_name = next(
        name
        for name in model.resolved_stage_order
        if model.post_operations[name]["kind"] == "relu"
    )
    query = _stage_query(model, concept="activation", bin_name=bin_name)
    activation_input, _ = query.boundaries[stage_name]
    query.solver.add(relu.symbolic_input_bin(activation_input, bin_name))
    status = query.solver.check()
    if status == z3.sat:
        return _materialize_stage_witness(model, query)
    if status == z3.unsat:
        raise _generation_error(
            model,
            "unreachable",
            "Z3 proved the ReLU input region has no legal witness under the composed operation",
            concept="activation",
            bin_name=bin_name,
        )
    raise _generation_error(
        model,
        "generation_inconclusive",
        "Z3 did not finish the composed ReLU input witness search",
        concept="activation",
        bin_name=bin_name,
    )


def formula_stimulus(
    model: MatMulModel, concept: str, bin_spec: Mapping[str, Any]
) -> dict[str, list[int]]:
    stage = model.post_operations.get(str(concept))
    if not isinstance(stage, Mapping) or stage.get("kind") != "llm_defined":
        raise _generation_error(
            model,
            "unsupported_known_feature",
            "target concept must name a solver-compiled formula DAG stage",
            concept=str(concept),
            bin_name=str(bin_spec.get("name", "")),
        )
    predicate = bin_spec.get("predicate")
    if not isinstance(predicate, Mapping):
        raise _generation_error(
            model,
            "metadata_missing",
            "Verifier formula-stage bin needs a declarative predicate",
            concept=str(concept),
            bin_name=str(bin_spec.get("name", "")),
        )

    query = _stage_query(
        model,
        concept=str(concept),
        bin_name=str(bin_spec.get("name", "")),
    )
    solver = query.solver
    _, target_value = query.boundaries[str(concept)]
    try:
        solver.add(_z3_predicate(target_value, predicate))
    except (TypeError, ValueError) as exc:
        raise _generation_error(
            model,
            "metadata_missing",
            str(exc),
            concept=str(concept),
            bin_name=str(bin_spec.get("name", "")),
        ) from exc
    status = solver.check()
    if status == z3.unsat:
        raise _generation_error(
            model,
            "unreachable",
            "Verifier predicate has no legal witness under the compiled operation",
            concept=str(concept),
            bin_name=str(bin_spec.get("name", "")),
        )
    if status != z3.sat:
        raise _generation_error(
            model,
            "generation_inconclusive",
            "solver did not finish the formula-stage witness search",
            concept=str(concept),
            bin_name=str(bin_spec.get("name", "")),
        )

    return _materialize_stage_witness(model, query)


def discriminating_stimuli(
    model: MatMulModel,
    checked: Callable[[str, dict[str, list[int]], str], dict[str, Any]],
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    one_hot = _base_stimulus(model)
    row, depth, column = min(1, model.m - 1), min(1, model.k - 1), min(1, model.n - 1)
    a_low, a_high = _integer_bounds(model.left["data_type"])
    b_low, b_high = _integer_bounds(model.right["data_type"])
    a_value = 2 if a_low <= 2 <= a_high else 1
    b_value = 3 if b_low <= 3 <= b_high else 1
    one_hot[str(model.left["data_object"])][row * model.k + depth] = a_value
    one_hot[str(model.right["data_object"])][depth * model.n + column] = b_value
    cases.append(
        checked(
            "canonical_one_hot_coordinate",
            one_hot,
            "distinguish row/column/K indexing and dropped terms",
        )
    )

    asymmetric = _base_stimulus(model)
    a_palette = [value for value in (-3, -1, 1, 2, 5) if a_low <= value <= a_high]
    b_palette = [value for value in (4, -2, 3, 1, -1) if b_low <= value <= b_high]
    if not a_palette:
        a_palette = [a_low]
    if not b_palette:
        b_palette = [b_low]
    asymmetric[str(model.left["data_object"])] = [
        a_palette[index % len(a_palette)] for index in range(model.m * model.k)
    ]
    asymmetric[str(model.right["data_object"])] = [
        b_palette[(index * 3 + 1) % len(b_palette)]
        for index in range(model.k * model.n)
    ]
    cases.append(
        checked(
            "canonical_asymmetric_matrix",
            asymmetric,
            "distinguish transpose, neighbor swap, and job association errors",
        )
    )

    if model.k >= 2 and a_low <= 1 <= a_high and b_low <= -1 <= b_high:
        cancellation = _base_stimulus(model)
        cancellation[str(model.left["data_object"])][0:2] = [1, 1]
        cancellation[str(model.right["data_object"])][0] = 1
        cancellation[str(model.right["data_object"])][model.n] = -1
        cases.append(
            checked(
                "canonical_exact_cancellation",
                cancellation,
                "distinguish signed reduction and exact cancellation",
            )
        )

    zero_after_nonzero = _base_stimulus(model)
    cases.append(
        checked(
            "canonical_zero_after_nonzero",
            zero_after_nonzero,
            "run after the asymmetric case to expose stale operation state",
        )
    )
    return cases
