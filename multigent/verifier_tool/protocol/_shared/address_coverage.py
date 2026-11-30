"""Classify an accepted address against the generic interface partitions."""


def address_alignment_bins(value: int, width: int) -> list[str]:
    hits = []
    if value == 0:
        hits.append("minimum")
    if value > 0 and value % 4 == 0:
        hits.append("aligned_interior")
    if width > 0 and value == (1 << width) - 1:
        hits.append("maximum")
    if (value & 0xFFF) in {0, 1, 0xFFE, 0xFFF}:
        hits.append("boundary_neighbor")
    return hits
