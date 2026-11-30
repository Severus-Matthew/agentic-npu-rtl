"""Compatibility imports for the original operation metadata API."""

from multigent.verifier_tool.operation.components.softmax.model import (
    CONCEPTS,
    FAMILY,
    TYPE_FIELDS,
    _base,
    _normalize,
    _rounded_division,
    candidates,
    classify,
    evaluate,
    events,
    mathematical_probabilities,
    object_roles,
    randomized_stimulus,
    unreachable_reason,
    validate_spec,
)

__all__ = [
    "CONCEPTS",
    "FAMILY",
    "TYPE_FIELDS",
    "_base",
    "_normalize",
    "_rounded_division",
    "candidates",
    "classify",
    "evaluate",
    "events",
    "mathematical_probabilities",
    "object_roles",
    "randomized_stimulus",
    "unreachable_reason",
    "validate_spec",
]
