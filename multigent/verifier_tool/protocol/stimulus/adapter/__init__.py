"""Public imports for the shared operation memory adapter."""

from ..._shared.operation_memory_adapter import (
    OperationMemoryAdapter,
    OperationMemoryAdapterError,
    build_address_windows,
    expected_elements,
    find_window_mapping,
    pack_words,
    unpack_words,
    word_count,
    adapter_word_count,
)

__all__ = [
    "OperationMemoryAdapter",
    "OperationMemoryAdapterError",
    "build_address_windows",
    "expected_elements",
    "find_window_mapping",
    "pack_words",
    "unpack_words",
    "word_count",
    "adapter_word_count",
]
