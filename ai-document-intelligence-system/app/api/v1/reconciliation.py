"""Thin REST endpoints for scoped cross-verification runs and discrepancy review."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_db_session,
    get_export_service,
    get_reconciliation_service,
    require_min_role,
    resolve_access_scope,
)
from app.core.security import AuthPrincipal
from app.db.models import ReconciliationRunStatus, UserRole
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.schemas.api_requests import (
    ReconcileRunRequest,
    ReconciliationReviewRequest,
)
from app.schemas.api_responses import (
    PaginatedResponse,
    ReconciliationItemResponse,
    ReconciliationRunDetailResponse,
    ReconciliationRunResponse,
    ReconciliationRunSummaryResponse,
)
from app.services.export_service import DataExportFormat, ExportService
from app.services.review_service import ReconciliationService

router = APIRouter()


@router.get("/runs", response_model=PaginatedResponse[ReconciliationRunSummaryResponse])
async def list_reconciliation_runs(
    status_filter: Annotated[ReconciliationRunStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    recon_service: ReconciliationService = Depends(get_reconciliation_service),  # noqa: B008
) -> PaginatedResponse[ReconciliationRunSummaryResponse]:
    """List persisted reconciliation runs within caller scope."""
    scope = await resolve_access_scope(principal, session)
    return await recon_service.list_runs(
        status=status_filter,
        limit=limit,
        offset=offset,
        scope=scope,
    )


@router.get("/runs/{run_id}", response_model=ReconciliationRunDetailResponse)
async def get_reconciliation_run(
    run_id: UUID,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    recon_service: ReconciliationService = Depends(get_reconciliation_service),  # noqa: B008
) -> ReconciliationRunDetailResponse:
    """Return status, counts, metadata, and verification items for a reconciliation run."""
    scope = await resolve_access_scope(principal, session)
    return await recon_service.get_run_detail(run_id=run_id, scope=scope)


@router.get("/export")
async def export_reconciliation(
    export_format: Annotated[DataExportFormat, Query(alias="format")] = DataExportFormat.CSV,
    run_id: Annotated[UUID | None, Query()] = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    needs_manual_review: Annotated[bool | None, Query()] = None,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    export_service: ExportService = Depends(get_export_service),  # noqa: B008
) -> Response:
    """Download scoped reconciliation records as CSV or JSON with Content-Disposition."""
    scope = await resolve_access_scope(principal, session)
    artifact = await export_service.export_reconciliations(
        export_format=export_format,
        run_id=run_id,
        status=status_filter,
        needs_manual_review=needs_manual_review,
        scope=scope,
    )
    return Response(
        content=artifact.content,
        media_type=artifact.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{artifact.filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/run", response_model=ReconciliationRunResponse)
async def run_reconciliation(
    payload: ReconcileRunRequest,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    recon_service: ReconciliationService = Depends(get_reconciliation_service),  # noqa: B008
) -> ReconciliationRunResponse:
    """Execute scoped PDF-to-PDF and PDF-to-Spreadsheet cross-verification."""
    scope = await resolve_access_scope(principal, session)
    return await recon_service.run_from_request(payload, actor=principal.subject, scope=scope)


@router.get("", response_model=PaginatedResponse[ReconciliationItemResponse])
async def list_reconciliation_results(
    run_id: Annotated[UUID | None, Query()] = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    needs_manual_review: Annotated[bool | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> PaginatedResponse[ReconciliationItemResponse]:
    """List active scoped cross-verification discrepancies and matches."""
    scope = await resolve_access_scope(principal, session)
    rows, total = await ReconciliationRepository(session).list_paginated(
        run_id=run_id,
        status=status_filter,
        needs_manual_review=needs_manual_review,
        limit=limit,
        offset=offset,
        scope=scope,
    )
    return PaginatedResponse[ReconciliationItemResponse](
        items=[ReconciliationItemResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch("/{record_id}/review", response_model=ReconciliationItemResponse)
@router.patch("/{record_id}/resolve", response_model=ReconciliationItemResponse)
async def review_reconciliation_item(
    record_id: UUID,
    payload: ReconciliationReviewRequest,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    recon_service: ReconciliationService = Depends(get_reconciliation_service),  # noqa: B008
) -> ReconciliationItemResponse:
    """Resolve or update review status on a scoped reconciliation record."""
    scope = await resolve_access_scope(principal, session)
    return await recon_service.review_discrepancy(
        record_id=record_id,
        request=payload,
        actor=principal.subject,
        scope=scope,
    )
