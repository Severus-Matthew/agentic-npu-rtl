"""Errors from contract-bound operation verification."""

class CanonicalOperationError(AssertionError):
    """A checked TB transaction does not match its Architect I/O metadata."""
