"""Canonical dense MatMul coverage."""

from .bins import bins_for_concept, populate_starter_bins, supported_concepts
from .classification import classify

__all__ = [
    "bins_for_concept",
    "classify",
    "populate_starter_bins",
    "supported_concepts",
]
