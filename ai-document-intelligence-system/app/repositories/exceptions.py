"""Domain exceptions raised by the repository layer."""

from __future__ import annotations


class RepositoryError(Exception):
    """Base exception for persistence and repository failures."""


class RecordNotFoundError(RepositoryError):
    """Raised when a requested entity does not exist."""


class OptimisticLockError(RepositoryError):
    """Raised when an update detects a stale optimistic-locking version."""


class DuplicateRecordError(RepositoryError):
    """Raised when an insert violates a uniqueness constraint."""
