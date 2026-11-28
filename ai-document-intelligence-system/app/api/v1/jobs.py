"""Thin REST endpoints for scoped background job status, progress, and reprocessing."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_db_session,
    get_ingestion_service,
    require_min_role,
    resolve_access_scope,
)
from app.core.security import AuthPrincipal
from app.db.models import JobStatus, UserRole
from app.repositories.exceptions import RecordNotFoundError
from app.repositories.job_repo import JobRepository
from app.schemas.api_requests import ReprocessJobRequest
from app.schemas.api_responses import JobStatusResponse, PaginatedResponse
from app.services.ingestion_service import IngestionService

router = APIRouter()


@router.get("", response_model=PaginatedResponse[JobStatusResponse])
async def list_jobs(
    status_filter: Annotated[JobStatus | None, Query(alias="status")] = None,
    queue_name: Annotated[str | None, Query()] = None,
    document_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> PaginatedResponse[JobStatusResponse]:
    """Return paginated active background jobs within caller access scope."""
    scope = await resolve_access_scope(principal, session)
    rows, total = await JobRepository(session).list_paginated(
        status=status_filter,
        queue_name=queue_name,
        document_id=document_id,
        limit=limit,
        offset=offset,
        scope=scope,
    )
    return PaginatedResponse[JobStatusResponse](
        items=[JobStatusResponse.model_validate(item) for item in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{job_id}", response_model=JobStatusResponse)
async def get_job_status(
    job_id: UUID,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> JobStatusResponse:
    """Return active job status within caller access scope."""
    scope = await resolve_access_scope(principal, session)
    job = await JobRepository(session).get_by_id(job_id, scope=scope)
    if job is None:
        raise RecordNotFoundError(f"Job {job_id} not found.")
    return JobStatusResponse.model_validate(job)


@router.post(
    "/{job_id}/reprocess",
    response_model=JobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reprocess_job(
    job_id: UUID,
    payload: ReprocessJobRequest | None = None,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    ingestion_service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> JobStatusResponse:
    """Re-enqueue processing for an existing scoped job."""
    scope = await resolve_access_scope(principal, session)
    body = payload or ReprocessJobRequest()
    return await ingestion_service.reprocess_job(
        job_id,
        force=body.force,
        actor=principal.subject,
        scope=scope,
    )
