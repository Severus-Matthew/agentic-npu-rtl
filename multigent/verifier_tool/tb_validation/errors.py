"""Errors from deterministic validation of frozen verifier artifacts."""


class ArtifactValidationError(RuntimeError):
    """A generated artifact violated a deterministic requirement."""
