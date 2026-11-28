"""Repository for transactional extraction upserts, scoping, and optimistic locking."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import selectinload

from ai_engine.validator import ExistingInvoiceRef
from app.core.security import AccessScope, build_unrestricted_scope, escape_ilike_pattern
from app.db.models import (
    Document,
    ExtractionRecord,
    LineItemRecord,
    ValidationIssueRecord,
)
from app.repositories.exceptions import OptimisticLockError, RecordNotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


class ExtractionRepository:
    """Async repository for ExtractionRecord, LineItemRecord, and ValidationIssueRecord."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def replace_document_extractions(
        self,
        document_id: UUID,
        records: Sequence[ExtractionRecord],
    ) -> list[ExtractionRecord]:
        """Atomically replace all extractions for a document (idempotent reprocessing)."""
        await self._session.execute(
            delete(ValidationIssueRecord).where(ValidationIssueRecord.document_id == document_id)
        )
        await self._session.execute(
            delete(ExtractionRecord).where(ExtractionRecord.document_id == document_id)
        )
        for record in records:
            self._session.add(record)
        await self._session.flush()
        return list(records)

    async def get_by_id(
        self,
        extraction_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> ExtractionRecord | None:
        """Fetch one active ExtractionRecord within access scope."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            select(ExtractionRecord)
            .where(ExtractionRecord.id == extraction_id, *eff.scope_filters(ExtractionRecord))
            .options(
                selectinload(ExtractionRecord.line_items),
                selectinload(ExtractionRecord.validation_issues),
            )
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_document(
        self,
        document_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> list[ExtractionRecord]:
        """Fetch active extractions for a document ordered by record_index."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            select(ExtractionRecord)
            .where(
                ExtractionRecord.document_id == document_id,
                *eff.scope_filters(ExtractionRecord),
            )
            .options(
                selectinload(ExtractionRecord.line_items),
                selectinload(ExtractionRecord.validation_issues),
            )
            .order_by(ExtractionRecord.record_index.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    @staticmethod
    def _build_filters(
        *,
        is_valid: bool | None = None,
        needs_manual_review: bool | None = None,
        supplier_name: str | None = None,
        invoice_number: str | None = None,
        document_id: UUID | None = None,
        scope: AccessScope | None = None,
    ) -> list[Any]:
        """Build scoped query predicates shared across listing and export endpoints."""
        eff = scope or build_unrestricted_scope()
        filters: list[Any] = eff.scope_filters(ExtractionRecord)
        if document_id is not None:
            filters.append(ExtractionRecord.document_id == document_id)
        if is_valid is not None:
            filters.append(ExtractionRecord.is_valid == is_valid)
        if needs_manual_review is not None:
            filters.append(ExtractionRecord.needs_manual_review == needs_manual_review)
        if supplier_name is not None:
            filters.append(
                ExtractionRecord.supplier_name.ilike(
                    f"%{escape_ilike_pattern(supplier_name)}%",
                    escape="\\",
                )
            )
        if invoice_number is not None:
            filters.append(
                ExtractionRecord.invoice_number.ilike(
                    f"%{escape_ilike_pattern(invoice_number)}%",
                    escape="\\",
                )
            )
        return filters

    async def list_paginated(
        self,
        *,
        is_valid: bool | None = None,
        needs_manual_review: bool | None = None,
        supplier_name: str | None = None,
        invoice_number: str | None = None,
        limit: int = 20,
        offset: int = 0,
        scope: AccessScope | None = None,
    ) -> tuple[list[ExtractionRecord], int]:
        """Return paginated active extractions scoped to caller access boundaries."""
        filters = self._build_filters(
            is_valid=is_valid,
            needs_manual_review=needs_manual_review,
            supplier_name=supplier_name,
            invoice_number=invoice_number,
            scope=scope,
        )

        count_stmt = select(func.count(ExtractionRecord.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        stmt = (
            select(ExtractionRecord)
            .where(*filters)
            .options(
                selectinload(ExtractionRecord.line_items),
                selectinload(ExtractionRecord.validation_issues),
            )
            .order_by(ExtractionRecord.created_at.desc(), ExtractionRecord.record_index.asc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total

    async def list_for_export(
        self,
        *,
        is_valid: bool | None = None,
        needs_manual_review: bool | None = None,
        supplier_name: str | None = None,
        invoice_number: str | None = None,
        document_id: UUID | None = None,
        limit: int = 10_000,
        scope: AccessScope | None = None,
    ) -> list[ExtractionRecord]:
        """Return active scoped extraction records for CSV/JSON export."""
        filters = self._build_filters(
            is_valid=is_valid,
            needs_manual_review=needs_manual_review,
            supplier_name=supplier_name,
            invoice_number=invoice_number,
            document_id=document_id,
            scope=scope,
        )
        stmt = (
            select(ExtractionRecord)
            .where(*filters)
            .options(
                selectinload(ExtractionRecord.line_items),
                selectinload(ExtractionRecord.validation_issues),
            )
            .order_by(ExtractionRecord.created_at.desc(), ExtractionRecord.record_index.asc())
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_existing_invoice_refs(
        self,
        *,
        exclude_document_id: UUID | None = None,
        detected_formats: Sequence[str] | None = None,
        scope: AccessScope | None = None,
    ) -> list[ExistingInvoiceRef]:
        """Return active lightweight invoice references strictly within access scope."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            select(
                Document.id,
                Document.sha256_hash,
                ExtractionRecord.invoice_number,
                ExtractionRecord.supplier_name,
            )
            .join(ExtractionRecord, ExtractionRecord.document_id == Document.id)
            .where(
                ExtractionRecord.deleted_at.is_(None),
                *eff.scope_filters(Document),
            )
        )
        if exclude_document_id is not None:
            stmt = stmt.where(Document.id != exclude_document_id)
        if detected_formats is not None:
            stmt = stmt.where(Document.detected_format.in_(list(detected_formats)))

        rows = (await self._session.execute(stmt)).all()
        return [
            ExistingInvoiceRef(
                document_id=str(row.id),
                file_hash=row.sha256_hash,
                invoice_number=row.invoice_number,
                supplier_name=row.supplier_name,
            )
            for row in rows
        ]

    async def apply_correction_with_lock(
        self,
        extraction_id: UUID,
        *,
        expected_version: int,
        updates: dict[str, Any],
        new_line_items: Sequence[LineItemRecord] | None,
        new_issues: Sequence[ValidationIssueRecord],
        scope: AccessScope | None = None,
    ) -> ExtractionRecord:
        """Update extraction fields with optimistic locking, scoping, and child replacement."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            update(ExtractionRecord)
            .where(
                ExtractionRecord.id == extraction_id,
                ExtractionRecord.version == expected_version,
                *eff.scope_filters(ExtractionRecord),
            )
            .values(
                **updates,
                is_manually_corrected=True,
                version=expected_version + 1,
            )
        )
        result = await self._session.execute(stmt)
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            exists = await self.get_by_id(extraction_id, scope=scope)
            if exists is None:
                raise RecordNotFoundError(f"Extraction {extraction_id} not found.")
            raise OptimisticLockError(
                f"Version conflict on extraction {extraction_id}: "
                f"expected {expected_version}, current {exists.version}."
            )

        extraction = await self.get_by_id(extraction_id, scope=scope)
        if extraction is None:
            raise RecordNotFoundError(f"Extraction {extraction_id} not found after update.")

        if new_line_items is not None:
            await self._session.execute(
                delete(LineItemRecord).where(LineItemRecord.extraction_id == extraction_id)
            )
            for item in new_line_items:
                self._session.add(item)

        await self._session.execute(
            delete(ValidationIssueRecord).where(
                ValidationIssueRecord.extraction_id == extraction_id
            )
        )
        for issue in new_issues:
            self._session.add(issue)

        await self._session.flush()
        refreshed = await self.get_by_id(extraction_id, scope=scope)
        assert refreshed is not None
        await self._session.refresh(refreshed, attribute_names=["line_items", "validation_issues"])
        return refreshed
