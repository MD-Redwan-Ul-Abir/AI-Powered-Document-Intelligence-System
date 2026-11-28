"""Repository for Document persistence, scoped deduplication, and soft deletion."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import (
    AuditLog,
    Document,
    DocumentStatus,
    ExtractionRecord,
    ProcessingJob,
    ReconciliationRecord,
    ValidationIssueRecord,
)
from app.repositories.exceptions import (
    DuplicateRecordError,
    OptimisticLockError,
    RecordNotFoundError,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


class DocumentRepository:
    """Async repository for Document CRUD, search asset updates, and soft deletion."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def create(self, document: Document) -> Document:
        """Persist a new Document, translating scoped unique conflicts to DuplicateRecordError."""
        self._session.add(document)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            await self._session.rollback()
            raise DuplicateRecordError(
                f"Document with sha256 '{document.sha256_hash}' already exists."
            ) from exc
        return document

    async def get_by_id(
        self,
        document_id: UUID,
        *,
        scope: AccessScope | None = None,
        include_deleted: bool = False,
    ) -> Document | None:
        """Fetch a Document respecting access scope and soft-delete visibility."""
        eff = scope or build_unrestricted_scope()
        stmt = select(Document).where(
            Document.id == document_id,
            *eff.scope_filters(Document, include_deleted=include_deleted),
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_detail_by_id(
        self,
        document_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> Document | None:
        """Fetch an active Document with extractions, line items, validation issues, and jobs."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            select(Document)
            .where(Document.id == document_id, *eff.scope_filters(Document))
            .options(
                selectinload(Document.extractions).selectinload(ExtractionRecord.line_items),
                selectinload(Document.extractions).selectinload(ExtractionRecord.validation_issues),
                selectinload(Document.jobs),
            )
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_sha256(
        self,
        sha256_hash: str,
        *,
        scope: AccessScope | None = None,
    ) -> Document | None:
        """Look up an active document by SHA-256 strictly within caller's owner/tenant bucket."""
        eff = scope or build_unrestricted_scope()
        stmt = select(Document).where(
            Document.sha256_hash == sha256_hash,
            *eff.exact_owner_filters(Document),
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_paginated(
        self,
        *,
        status: DocumentStatus | None = None,
        detected_format: str | None = None,
        limit: int = 20,
        offset: int = 0,
        scope: AccessScope | None = None,
    ) -> tuple[list[Document], int]:
        """Return paginated active documents scoped to caller access boundaries."""
        eff = scope or build_unrestricted_scope()
        filters: list[Any] = eff.scope_filters(Document)
        if status is not None:
            filters.append(Document.status == status.value)
        if detected_format is not None:
            filters.append(Document.detected_format == detected_format)

        count_stmt = select(func.count(Document.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        list_stmt = (
            select(Document)
            .where(*filters)
            .order_by(Document.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.execute(list_stmt)).scalars().all())
        return rows, total

    async def verify_ids_in_scope(
        self,
        document_ids: list[UUID],
        *,
        scope: AccessScope | None = None,
    ) -> None:
        """Raise RecordNotFoundError if any requested document ID is missing or out of scope."""
        if not document_ids:
            return
        eff = scope or build_unrestricted_scope()
        stmt = select(Document.id).where(
            Document.id.in_(document_ids),
            *eff.scope_filters(Document),
        )
        found = set((await self._session.execute(stmt)).scalars().all())
        missing = [str(doc_id) for doc_id in document_ids if doc_id not in found]
        if missing:
            raise RecordNotFoundError(f"Document(s) not found: {', '.join(missing)}")

    async def list_all_completed(
        self,
        *,
        document_ids: list[UUID] | None = None,
        scope: AccessScope | None = None,
    ) -> list[Document]:
        """Load active completed/review documents with extractions for scoped reconciliation."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            select(Document)
            .where(
                Document.status.in_(
                    [DocumentStatus.COMPLETED.value, DocumentStatus.NEEDS_REVIEW.value]
                ),
                *eff.scope_filters(Document),
            )
            .options(
                selectinload(Document.extractions).selectinload(ExtractionRecord.line_items),
            )
            .order_by(Document.created_at.asc())
        )
        if document_ids:
            stmt = stmt.where(Document.id.in_(document_ids))
        return list((await self._session.execute(stmt)).scalars().all())

    async def update_status_with_lock(
        self,
        document_id: UUID,
        *,
        expected_version: int,
        new_status: DocumentStatus,
        error_message: str | None = None,
        scope: AccessScope | None = None,
    ) -> int:
        """Update active document status using optimistic locking and return new version."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            update(Document)
            .where(
                Document.id == document_id,
                Document.version == expected_version,
                *eff.scope_filters(Document),
            )
            .values(
                status=new_status.value,
                error_message=error_message,
                version=expected_version + 1,
            )
        )
        result = await self._session.execute(stmt)
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            raise OptimisticLockError(
                f"Stale version {expected_version} or missing document {document_id}."
            )
        return expected_version + 1

    async def update_processing_results(
        self,
        document_id: UUID,
        *,
        status: DocumentStatus,
        page_count: int | None,
        ocr_confidence: float | None,
        raw_text: str | None,
        embedding: list[float] | None,
        error_message: str | None = None,
    ) -> None:
        """Persist parsed text, vector embedding, and PostgreSQL tsvector on an active document."""
        bind = self._session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else "sqlite"

        values: dict[str, Any] = {
            "status": status.value,
            "page_count": page_count,
            "ocr_confidence": ocr_confidence,
            "raw_text": raw_text,
            "embedding": embedding,
            "error_message": error_message,
            "version": Document.version + 1,
        }
        if dialect_name == "postgresql" and raw_text:
            values["search_vector"] = func.to_tsvector("english", raw_text)
        elif raw_text:
            values["search_vector"] = raw_text.lower()

        stmt = (
            update(Document)
            .where(Document.id == document_id, Document.deleted_at.is_(None))
            .values(**values)
        )
        result = await self._session.execute(stmt)
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            raise RecordNotFoundError(f"Document {document_id} not found.")

    async def soft_delete_by_id(
        self,
        document_id: UUID,
        *,
        scope: AccessScope | None = None,
        actor: str = "api",
    ) -> Document:
        """Soft-delete a document and its child records while preserving immutable audit logs."""
        doc = await self.get_by_id(document_id, scope=scope, include_deleted=False)
        if doc is None:
            raise RecordNotFoundError(f"Document {document_id} not found.")

        now = datetime.now(UTC)
        await self._session.execute(
            update(Document)
            .where(Document.id == doc.id, Document.deleted_at.is_(None))
            .values(deleted_at=now, version=Document.version + 1)
        )
        await self._session.execute(
            update(ExtractionRecord)
            .where(ExtractionRecord.document_id == doc.id, ExtractionRecord.deleted_at.is_(None))
            .values(deleted_at=now)
        )
        await self._session.execute(
            update(ProcessingJob)
            .where(ProcessingJob.document_id == doc.id, ProcessingJob.deleted_at.is_(None))
            .values(deleted_at=now)
        )
        await self._session.execute(
            update(ValidationIssueRecord)
            .where(
                ValidationIssueRecord.document_id == doc.id,
                ValidationIssueRecord.deleted_at.is_(None),
            )
            .values(deleted_at=now)
        )
        await self._session.execute(
            update(ReconciliationRecord)
            .where(
                ReconciliationRecord.source_document_id == doc.id,
                ReconciliationRecord.deleted_at.is_(None),
            )
            .values(deleted_at=now)
        )
        self._session.add(
            AuditLog(
                document_id=doc.id,
                owner_id=doc.owner_id,
                tenant_id=doc.tenant_id,
                stage="lifecycle",
                action="document_deleted",
                actor=actor,
                details={"filename": doc.filename, "deleted_at": now.isoformat()},
            )
        )
        await self._session.flush()
        return doc

    async def delete_by_id(
        self,
        document_id: UUID,
        *,
        scope: AccessScope | None = None,
        actor: str = "api",
    ) -> Document:
        """Soft-delete document cleanly while preserving immutable audit history."""
        return await self.soft_delete_by_id(document_id, scope=scope, actor=actor)
