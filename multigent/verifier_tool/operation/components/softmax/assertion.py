"""External invariants for softmax."""

from __future__ import annotations


def assert_invariants(spec, *, tensor, chunks, repeated, convert, check):
    scores, (_, columns), _ = tensor("softmax_scores")
    out, _, _ = tensor("softmax_probabilities", True)
    keep = (
        tensor("softmax_mask")[0]
        if spec["mask_mode"] == "binary_keep"
        else [1] * len(scores)
    )
    row_keys, row_outputs = [], []
    for row, bits, result in zip(
        chunks(scores, columns), chunks(keep, columns), chunks(out, columns)
    ):
        check(
            "softmax.output_range",
            all(0 <= v <= spec["output_maximum"] for v in result),
        )
        active = [(score, value) for score, bit, value in zip(row, bits, result) if bit]
        for bit, value in zip(bits, result):
            if not bit:
                check("softmax.excluded_zero", value == 0)
        if not active:
            check("softmax.empty_row_zero", not any(result))
        repeated(
            [[score] for score, _ in active],
            [value for _, value in active],
            "softmax.equal_scores",
        )
        ordered = sorted(active)
        if len(ordered) > 1:
            check(
                "softmax.score_order",
                all(a[1] <= b[1] for a, b in zip(ordered, ordered[1:])),
            )
        if spec["division"]["kind"] == "exact_divide" and spec["rounding"] == "floor":
            check("softmax.floor_mass_bound", sum(result) <= spec["output_scale"])
        row_keys.append([*row, *bits])
        row_outputs.append(result)
    repeated(row_keys, row_outputs, "softmax.equal_rows")
