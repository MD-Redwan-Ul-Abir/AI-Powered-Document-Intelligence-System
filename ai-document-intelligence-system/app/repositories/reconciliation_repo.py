"""Repository for persisting and reviewing cross-verification reconciliation runs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, update

from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import ReconciliationRecord
from app.repositories.exceptions import RecordNotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


class ReconciliationRepository:
    """Async repository for ReconciliationRecord queries and review updates."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def create_many(
        self,
        records: Sequence[ReconciliationRecord],
    ) -> list[ReconciliationRecord]:
        """Persist all reconciliation records from a verification run."""
        for record in records:
            self._session.add(record)
        await self._session.flush()
        return list(records)

    async def list_paginated(
        self,
        *,
        run_id: UUID | None = None,
        status: str | None = None,
        needs_manual_review: bool | None = None,
        limit: int = 20,
        offset: int = 0,
        scope: AccessScope | None = None,
    ) -> tuple[list[ReconciliationRecord], int]:
        """Return paginated active reconciliation records within access scope."""
        eff = scope or build_unrestricted_scope()
        filters: list[Any] = eff.scope_filters(ReconciliationRecord)
        if run_id is not None:
            filters.append(ReconciliationRecord.run_id == run_id)
        if status is not None:
            filters.append(ReconciliationRecord.status == status)
        if needs_manual_review is not None:
            filters.append(ReconciliationRecord.needs_manual_review == needs_manual_review)

        count_stmt = select(func.count(ReconciliationRecord.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        stmt = (
            select(ReconciliationRecord)
            .where(*filters)
            .order_by(ReconciliationRecord.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total

    async def update_review(
        self,
        record_id: UUID,
        *,
        needs_manual_review: bool,
        reviewed_by: str,
        resolution_note: str | None,
        scope: AccessScope | None = None,
    ) -> ReconciliationRecord:
        """Update review status and resolution note on a scoped active reconciliation item."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            update(ReconciliationRecord)
            .where(
                ReconciliationRecord.id == record_id,
                *eff.scope_filters(ReconciliationRecord),
            )
            .values(
                needs_manual_review=needs_manual_review,
                reviewed_by=reviewed_by,
                resolution_note=resolution_note,
            )
        )
        result = await self._session.execute(stmt)
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            raise RecordNotFoundError(f"ReconciliationRecord {record_id} not found.")

        fetched = await self._session.execute(
            select(ReconciliationRecord).where(
                ReconciliationRecord.id == record_id,
                *eff.scope_filters(ReconciliationRecord),
            )
        )
        record = fetched.scalar_one()
        await self._session.refresh(record)
        return record
