"""Storage backend abstraction and streaming local date-partitioned file store."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, ConfigDict

from app.core.security import sanitize_filename
from document_pipeline.exceptions import DocumentProcessingError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = logging.getLogger(__name__)


class StoredObjectMetadata(BaseModel):
    """Metadata returned after streaming a file to storage."""

    model_config = ConfigDict(frozen=True)

    storage_key: str
    resolved_path: Path
    size_bytes: int
    sha256_hash: str


class StorageBackend(Protocol):
    """Swappable storage abstraction (local filesystem, S3, or MinIO)."""

    async def save_stream(
        self,
        document_id: str,
        filename: str,
        stream: AsyncIterator[bytes],
        *,
        max_bytes: int,
        created_at: datetime | None = None,
    ) -> StoredObjectMetadata:
        """Persist an incoming byte stream without loading the full file into memory."""

    async def resolve_path(self, storage_key: str) -> Path:
        """Resolve a storage key to an accessible local Path."""

    async def delete(self, storage_key: str) -> None:
        """Delete a stored object if it exists."""


class LocalStorageBackend:
    """Date-partitioned local disk storage: {base}/{yyyy}/{mm}/{dd}/{doc_id}/{filename}."""

    def __init__(self, base_path: Path) -> None:
        """Initialize local storage root directory."""
        self._base_path = base_path.resolve()
        self._base_path.mkdir(parents=True, exist_ok=True)

    async def save_stream(
        self,
        document_id: str,
        filename: str,
        stream: AsyncIterator[bytes],
        *,
        max_bytes: int,
        created_at: datetime | None = None,
    ) -> StoredObjectMetadata:
        """Write stream chunks incrementally to disk while computing SHA-256."""
        ts = created_at or datetime.now(UTC)
        safe_name = sanitize_filename(filename)
        relative_dir = Path(f"{ts:%Y}") / f"{ts:%m}" / f"{ts:%d}" / document_id
        target_dir = (self._base_path / relative_dir).resolve()
        if not target_dir.is_relative_to(self._base_path):
            raise DocumentProcessingError("Invalid storage target path.")
        target_dir.mkdir(parents=True, exist_ok=True)

        final_path = target_dir / safe_name
        part_path = target_dir / f".{safe_name}.part"
        storage_key = (relative_dir / safe_name).as_posix()

        digest = hashlib.sha256()
        total_bytes = 0

        try:
            with part_path.open("wb") as handle:
                async for chunk in stream:
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise DocumentProcessingError(
                            f"Upload exceeds maximum allowed size ({max_bytes} bytes)."
                        )
                    digest.update(chunk)
                    await asyncio.to_thread(handle.write, chunk)
            await asyncio.to_thread(part_path.replace, final_path)
        except Exception:
            if part_path.exists():
                part_path.unlink(missing_ok=True)
            raise

        logger.info(
            "Stored streamed file",
            extra={"storage_key": storage_key, "size_bytes": total_bytes},
        )
        return StoredObjectMetadata(
            storage_key=storage_key,
            resolved_path=final_path,
            size_bytes=total_bytes,
            sha256_hash=digest.hexdigest(),
        )

    async def resolve_path(self, storage_key: str) -> Path:
        """Resolve storage_key safely inside base_path."""
        candidate = (self._base_path / storage_key).resolve()
        if not candidate.is_relative_to(self._base_path):
            raise DocumentProcessingError(f"Unsafe storage key: {storage_key}")
        return candidate

    async def delete(self, storage_key: str) -> None:
        """Remove a stored file and prune its document folder if empty."""
        target = await self.resolve_path(storage_key)
        if target.exists():
            target.unlink(missing_ok=True)
        parent = target.parent
        if parent.exists() and parent != self._base_path and not any(parent.iterdir()):
            parent.rmdir()
