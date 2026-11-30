"""External invariants for attention_qk."""

from __future__ import annotations


def assert_invariants(spec, *, tensor, chunks, repeated, convert, check):
    q, (rows, depth), _ = tensor("query_matrix")
    k, (columns, _), _ = tensor("key_matrix")
    out, _, dtype = tensor("attention_score_matrix", True)
    qr, kr, result = chunks(q, depth), chunks(k, depth), chunks(out, columns)
    initial = int(spec["score_accumulator_initialization"])
    zero = convert(initial, dtype, spec["result_data_type"]["conversion"])
    for r in range(rows):
        for c in range(columns):
            if not any(qr[r]) or not any(kr[c]):
                check("qk.zero_operand", result[r][c] == zero)
    repeated(qr, result, "qk.equal_queries")
    repeated(
        kr,
        [[result[r][c] for r in range(rows)] for c in range(columns)],
        "qk.equal_keys",
    )
