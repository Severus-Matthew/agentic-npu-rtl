"""External invariants for attention_mask."""

from __future__ import annotations


def assert_invariants(spec, *, tensor, chunks, repeated, convert, check):
    values, _, _ = tensor("scaled_attention_score_matrix")
    keep, _, _ = tensor("attention_mask")
    out, _, dtype = tensor("masked_attention_score_matrix", True)
    for value, bit, result in zip(values, keep, out):
        if bit == 0:
            check("mask.excluded_zero", result == 0)
        else:
            check(
                "mask.kept_value",
                result == convert(value, dtype, spec["result_data_type"]["conversion"]),
            )
