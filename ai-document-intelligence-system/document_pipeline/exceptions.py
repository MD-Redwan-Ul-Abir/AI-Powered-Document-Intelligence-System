"""Domain-specific exceptions for document ingestion, OCR, and parsing."""

from __future__ import annotations


class DocumentProcessingError(Exception):
    """Base exception for all document pipeline failures."""

    def __init__(self, message: str, *, file_path: str | None = None) -> None:
        """Initialize the error with a message and optional file context."""
        self.file_path = file_path
        super().__init__(message)


class CorruptedFileError(DocumentProcessingError):
    """Raised when a file is missing, empty, truncated, or fails signature checks."""


class UnsupportedFormatError(DocumentProcessingError):
    """Raised when a file's detected signature does not match any supported format."""
