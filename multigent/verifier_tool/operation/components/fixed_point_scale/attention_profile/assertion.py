"""External invariants for attention_scale."""

from __future__ import annotations


def assert_invariants(spec, *, tensor, chunks, repeated, convert, check):
    values, _, _ = tensor("attention_score_matrix")
    out, _, _ = tensor("scaled_attention_score_matrix", True)
    for value, result in zip(values, out):
        if value == 0:
            check("scale.zero_preserved", result == 0)
    repeated([[v] for v in values], out, "scale.equal_inputs")
    if spec["result_data_type"]["conversion"] == "exact":
        ordered = sorted(zip(values, out))
        check(
            "scale.monotonic", all(a[1] <= b[1] for a, b in zip(ordered, ordered[1:]))
        )
