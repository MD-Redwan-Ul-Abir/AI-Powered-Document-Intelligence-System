"""Thin REST endpoints for scoped cross-verification runs and discrepancy review."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_db_session,
    get_reconciliation_service,
    require_min_role,
    resolve_access_scope,
)
from app.core.security import AuthPrincipal
from app.db.models import UserRole
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.schemas.api_requests import (
    ReconcileRunRequest,
    ReconciliationReviewRequest,
)
from app.schemas.api_responses import (
    PaginatedResponse,
    ReconciliationItemResponse,
    ReconciliationRunResponse,
)
from app.services.review_service import ReconciliationService

router = APIRouter()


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
