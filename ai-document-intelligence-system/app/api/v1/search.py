"""Thin REST endpoints for scoped hybrid keyword + semantic search."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_db_session,
    get_search_service,
    require_min_role,
    resolve_access_scope,
)
from app.core.security import AuthPrincipal
from app.db.models import DocumentStatus, UserRole
from app.schemas.api_requests import HybridSearchRequest, SearchMode
from app.schemas.api_responses import HybridSearchResponse
from app.services.search_service import SearchService

router = APIRouter()


@router.post("", response_model=HybridSearchResponse)
async def search_documents_post(
    payload: HybridSearchRequest,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    search_service: SearchService = Depends(get_search_service),  # noqa: B008
) -> HybridSearchResponse:
    """Execute scoped hybrid keyword + semantic search with JSON request filters."""
    scope = await resolve_access_scope(principal, session)
    return await search_service.search(payload, scope=scope)


@router.get("", response_model=HybridSearchResponse)
async def search_documents_get(
    q: Annotated[str, Query(min_length=1, max_length=500)],
    mode: Annotated[SearchMode, Query()] = SearchMode.HYBRID,
    supplier_name: Annotated[str | None, Query(max_length=255)] = None,
    status_filter: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    needs_review: Annotated[bool | None, Query()] = None,
    date_from: Annotated[str | None, Query(max_length=10)] = None,
    date_to: Annotated[str | None, Query(max_length=10)] = None,
    semantic_weight: Annotated[float, Query(ge=0.0, le=1.0)] = 0.5,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    search_service: SearchService = Depends(get_search_service),  # noqa: B008
) -> HybridSearchResponse:
    """Execute scoped hybrid keyword + semantic search via query parameters."""
    scope = await resolve_access_scope(principal, session)
    try:
        request = HybridSearchRequest(
            query=q,
            mode=mode,
            supplier_name=supplier_name,
            status=status_filter,
            needs_review=needs_review,
            date_from=date_from,
            date_to=date_to,
            semantic_weight=semantic_weight,
            limit=limit,
            offset=offset,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=jsonable_encoder(exc.errors()),
        ) from exc
    return await search_service.search(request, scope=scope)
