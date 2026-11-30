"""Indexed block results over explicit symbolic operands and coordinates."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import z3

from ...integer_arithmetic import integer_bounds
from ...symbolic_arithmetic import symbolic_reduction_trace, symbolic_result_conversion
from ..dot_product import product_terms


def _operand_array(values: Sequence[z3.ArithRef]) -> z3.ArrayRef:
    array = z3.K(z3.IntSort(), 0)
    for index, item in enumerate(values):
        array = z3.Store(array, index, item)
    return array


def symbolic_block_matmul(
    left: Sequence[z3.ArithRef],
    right: Sequence[z3.ArithRef],
    coordinates: Sequence[z3.ArithRef],
    spec: Mapping[str, Any],
) -> tuple[tuple[z3.ArithRef, ...], tuple[z3.BoolRef, ...]]:
    """Return slot-ordered results and constraints on legal block selection."""
    shape = spec["shape"]
    rows, cols, depth, slots = (
        shape[key] for key in ("rows", "columns", "depth", "slots")
    )
    block_rows, block_columns = spec["block_rows"], spec["block_columns"]
    grid_rows = (rows + block_rows - 1) // block_rows
    grid_columns = (cols + block_columns - 1) // block_columns
    if (len(left), len(right), len(coordinates)) != (
        rows * depth,
        cols * depth,
        2 * slots,
    ):
        raise ValueError(
            "Indexed-block operands or coordinates do not match their shape"
        )

    a, b = _operand_array(left), _operand_array(right)
    outputs = []
    guards = []
    selected = []
    for slot in range(slots):
        row_block, column_block = coordinates[2 * slot : 2 * slot + 2]
        inactive = z3.And(row_block == -1, column_block == -1)
        in_range = z3.And(
            row_block >= 0,
            row_block < grid_rows,
            column_block >= 0,
            column_block < grid_columns,
        )
        guards.append(z3.Or(inactive, in_range))
        selected.append(
            z3.If(inactive, -slot - 1, row_block * grid_columns + column_block)
        )
        for local_row in range(block_rows):
            row = row_block * block_rows + local_row
            for local_column in range(block_columns):
                column = column_block * block_columns + local_column
                terms = product_terms(
                    [z3.Select(a, row * depth + k) for k in range(depth)],
                    [
                        z3.Select(
                            b,
                            (
                                column * depth + k
                                if spec["right_transposed"]
                                else k * cols + column
                            ),
                        )
                        for k in range(depth)
                    ],
                )
                value, _, _ = symbolic_reduction_trace(
                    terms, spec["accumulator_data_type"], spec["reduction_conversion"]
                )
                value = symbolic_result_conversion(
                    value, spec["result_data_type"], spec["result_conversion"]
                )
                result = z3.If(z3.And(in_range, row < rows, column < cols), value, 0)
                if spec["result_conversion"] == "exact":
                    low, high = integer_bounds(spec["result_data_type"])
                    guards.append(z3.And(result >= low, result <= high))
                outputs.append(result)

    if len(selected) > 1 and spec["duplicate_policy"] == "forbid":
        guards.append(z3.Distinct(*selected))
    return tuple(outputs), tuple(guards)
