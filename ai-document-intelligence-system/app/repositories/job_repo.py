"""Repository for background ProcessingJob tracking and progress updates."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, update

from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import JobStatus, ProcessingJob
from app.repositories.exceptions import RecordNotFoundError

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


class JobRepository:
    """Async repository for ProcessingJob lifecycle management."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def create(self, job: ProcessingJob) -> ProcessingJob:
        """Persist a new ProcessingJob row."""
        self._session.add(job)
        await self._session.flush()
        return job

    async def get_by_id(
        self,
        job_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> ProcessingJob | None:
        """Fetch an active ProcessingJob by ID within access scope."""
        eff = scope or build_unrestricted_scope()
        stmt = select(ProcessingJob).where(
            ProcessingJob.id == job_id,
            *eff.scope_filters(ProcessingJob),
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_latest_for_document(
        self,
        document_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> ProcessingJob | None:
        """Fetch the most recent active job for a document within access scope."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            select(ProcessingJob)
            .where(
                ProcessingJob.document_id == document_id,
                *eff.scope_filters(ProcessingJob),
            )
            .order_by(ProcessingJob.created_at.desc())
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_paginated(
        self,
        *,
        status: JobStatus | None = None,
        queue_name: str | None = None,
        document_id: UUID | None = None,
        limit: int = 20,
        offset: int = 0,
        scope: AccessScope | None = None,
    ) -> tuple[list[ProcessingJob], int]:
        """Return paginated active processing jobs scoped to caller boundaries."""
        eff = scope or build_unrestricted_scope()
        filters: list[Any] = eff.scope_filters(ProcessingJob)
        if status is not None:
            filters.append(ProcessingJob.status == status.value)
        if queue_name is not None:
            filters.append(ProcessingJob.queue_name == queue_name)
        if document_id is not None:
            filters.append(ProcessingJob.document_id == document_id)

        count_stmt = select(func.count(ProcessingJob.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        stmt = (
            select(ProcessingJob)
            .where(*filters)
            .order_by(ProcessingJob.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total

    async def set_celery_task_id(self, job_id: UUID, task_id: str) -> None:
        """Attach the dispatched Celery task UUID to a job."""
        stmt = (
            update(ProcessingJob).where(ProcessingJob.id == job_id).values(celery_task_id=task_id)
        )
        await self._session.execute(stmt)

    async def update_progress(
        self,
        job_id: UUID,
        *,
        status: JobStatus,
        progress_percent: int,
        current_stage: str,
        error_message: str | None = None,
        increment_attempt: bool = False,
    ) -> None:
        """Update job progress, stage, and timestamps idempotently."""
        values: dict[str, Any] = {
            "status": status.value,
            "progress_percent": max(0, min(100, progress_percent)),
            "current_stage": current_stage,
            "error_message": error_message,
        }
        now = datetime.now(UTC)
        if status == JobStatus.RUNNING:
            values["started_at"] = now
        if status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
            values["completed_at"] = now
        if increment_attempt:
            values["attempt_count"] = ProcessingJob.attempt_count + 1

        stmt = update(ProcessingJob).where(ProcessingJob.id == job_id).values(**values)
        result = await self._session.execute(stmt)
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            raise RecordNotFoundError(f"ProcessingJob {job_id} not found.")
