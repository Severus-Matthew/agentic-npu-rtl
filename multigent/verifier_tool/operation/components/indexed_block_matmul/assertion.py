"""External invariants for block_matmul."""

from __future__ import annotations


def assert_invariants(spec, *, tensor, chunks, repeated, convert, check):
    _, (rows, _), _ = tensor("left_operand_matrix")
    _, right_shape, _ = tensor("right_operand_matrix")
    columns = right_shape[0 if spec["right_transposed"] else 1]
    indices, _, _ = tensor("block_coordinates")
    out, (_, bm, bn), _ = tensor("block_result", True)
    tiles = chunks(out, bm * bn)
    coordinates = chunks(indices, 2)
    for (rb, cb), tile in zip(coordinates, tiles):
        if (rb, cb) != (-1, -1) and not (
            0 <= rb < (rows + bm - 1) // bm and 0 <= cb < (columns + bn - 1) // bn
        ):
            raise AssertionError(
                "external_operation.block_coordinate_domain: illegal input coordinate"
            )
        for lr in range(bm):
            for lc in range(bn):
                if (
                    (rb, cb) == (-1, -1)
                    or rb * bm + lr >= rows
                    or cb * bn + lc >= columns
                ):
                    check("block.padding_zero", tile[lr * bn + lc] == 0)
    repeated(coordinates, tiles, "block.duplicate_tile_equal")
