"""External invariants for sparse attention."""

from __future__ import annotations


def assert_invariants(spec, *, tensor, chunks, repeated, convert, check):
    _, (rows, _), _ = tensor("query_matrix")
    values, (keys, width), _ = tensor("value_matrix")
    keep, _, _ = tensor("attention_mask")
    out, _, _ = tensor("attention_result", True)
    result = chunks(out, width)
    for r in range(rows):
        if not any(keep[r * keys : (r + 1) * keys]):
            check("sparse.empty_row_zero", not any(result[r]))
    columns = [[values[k * width + c] for k in range(keys)] for c in range(width)]
    output_columns = [[result[r][c] for r in range(rows)] for c in range(width)]
    for column, output in zip(columns, output_columns):
        if not any(column):
            check("sparse.zero_value_column", not any(output))
    repeated(columns, output_columns, "sparse.equal_value_columns")
