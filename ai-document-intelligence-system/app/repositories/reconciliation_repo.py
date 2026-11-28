"""Repository for persisting and reviewing cross-verification reconciliation runs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, update

from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import ReconciliationRecord, ReconciliationRun, ReconciliationRunStatus
from app.repositories.exceptions import RecordNotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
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

    @staticmethod
    def _build_filters(
        *,
        run_id: UUID | None = None,
        status: str | None = None,
        needs_manual_review: bool | None = None,
        scope: AccessScope | None = None,
    ) -> list[Any]:
        """Build scoped query predicates for reconciliation item listing and exports."""
        eff = scope or build_unrestricted_scope()
        filters: list[Any] = eff.scope_filters(ReconciliationRecord)
        if run_id is not None:
            filters.append(ReconciliationRecord.run_id == run_id)
        if status is not None:
            filters.append(ReconciliationRecord.status == status)
        if needs_manual_review is not None:
            filters.append(ReconciliationRecord.needs_manual_review == needs_manual_review)
        return filters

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
        filters = self._build_filters(
            run_id=run_id,
            status=status,
            needs_manual_review=needs_manual_review,
            scope=scope,
        )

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

    async def list_for_export(
        self,
        *,
        run_id: UUID | None = None,
        status: str | None = None,
        needs_manual_review: bool | None = None,
        limit: int = 10_000,
        scope: AccessScope | None = None,
    ) -> list[ReconciliationRecord]:
        """Return active reconciliation records within caller scope for CSV/JSON export."""
        filters = self._build_filters(
            run_id=run_id,
            status=status,
            needs_manual_review=needs_manual_review,
            scope=scope,
        )
        stmt = (
            select(ReconciliationRecord)
            .where(*filters)
            .order_by(ReconciliationRecord.created_at.desc())
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_by_run(
        self,
        run_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> list[ReconciliationRecord]:
        """Return all active reconciliation items produced for a given run_id in scope."""
        return await self.list_for_export(run_id=run_id, scope=scope)

    async def count_needs_review_for_run(
        self,
        run_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> int:
        """Count active reconciliation items still needing manual review for run_id."""
        filters = self._build_filters(
            run_id=run_id,
            needs_manual_review=True,
            scope=scope,
        )
        stmt = select(func.count(ReconciliationRecord.id)).where(*filters)
        return int((await self._session.execute(stmt)).scalar_one())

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


class ReconciliationRunRepository:
    """Async repository for persisting and querying batch ReconciliationRun metadata."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def create(self, run: ReconciliationRun) -> ReconciliationRun:
        """Persist a new ReconciliationRun metadata row."""
        self._session.add(run)
        await self._session.flush()
        return run

    async def mark_finished(
        self,
        run_id: UUID,
        *,
        status: ReconciliationRunStatus,
        total_checked: int,
        matched_count: int,
        mismatch_count: int,
        needs_review_count: int,
        completed_at: datetime,
        error_summary: str | None = None,
    ) -> ReconciliationRun:
        """Update terminal run summary counters, status, and completion timestamp."""
        stmt = (
            update(ReconciliationRun)
            .where(ReconciliationRun.id == run_id)
            .values(
                status=status.value,
                total_checked=total_checked,
                matched_count=matched_count,
                mismatch_count=mismatch_count,
                needs_review_count=needs_review_count,
                error_summary=error_summary,
                completed_at=completed_at,
            )
        )
        await self._session.execute(stmt)
        fetched = await self._session.execute(
            select(ReconciliationRun).where(ReconciliationRun.id == run_id)
        )
        run = fetched.scalar_one()
        await self._session.refresh(run)
        return run

    async def update_needs_review_count(self, run_id: UUID, *, needs_review_count: int) -> None:
        """Synchronize unresolved needs_review_count on parent run after manual item review."""
        stmt = (
            update(ReconciliationRun)
            .where(ReconciliationRun.id == run_id, ReconciliationRun.deleted_at.is_(None))
            .values(needs_review_count=needs_review_count)
        )
        await self._session.execute(stmt)

    async def get_by_id(
        self,
        run_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> ReconciliationRun | None:
        """Fetch an active ReconciliationRun by run_id within caller scope."""
        eff = scope or build_unrestricted_scope()
        stmt = select(ReconciliationRun).where(
            ReconciliationRun.id == run_id,
            *eff.scope_filters(ReconciliationRun),
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_paginated(
        self,
        *,
        status: ReconciliationRunStatus | None = None,
        limit: int = 20,
        offset: int = 0,
        scope: AccessScope | None = None,
    ) -> tuple[list[ReconciliationRun], int]:
        """List active reconciliation runs ordered newest-first within caller scope."""
        eff = scope or build_unrestricted_scope()
        filters: list[Any] = eff.scope_filters(ReconciliationRun)
        if status is not None:
            filters.append(ReconciliationRun.status == status.value)

        count_stmt = select(func.count(ReconciliationRun.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        stmt = (
            select(ReconciliationRun)
            .where(*filters)
            .order_by(ReconciliationRun.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total
