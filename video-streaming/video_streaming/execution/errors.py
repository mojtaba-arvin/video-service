"""Lightweight execution exceptions shared without supervisor dependencies."""


class ProcessTreeTerminationError(RuntimeError):
    """Raised when one or more descendants survive forced termination."""
