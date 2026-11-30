"""Compatibility imports for the original operation metadata API."""

from multigent.verifier_tool.operation.components.indexed_block_matmul.model import (
    BlockElement,
    CONCEPTS,
    FAMILY,
    TYPE_FIELDS,
    assert_block_records,
    block_elements,
    classify,
    evaluate,
    events,
    object_roles,
    unreachable_reason,
    validate_spec,
)

__all__ = [
    "BlockElement",
    "CONCEPTS",
    "FAMILY",
    "TYPE_FIELDS",
    "assert_block_records",
    "block_elements",
    "classify",
    "evaluate",
    "events",
    "object_roles",
    "unreachable_reason",
    "validate_spec",
]
