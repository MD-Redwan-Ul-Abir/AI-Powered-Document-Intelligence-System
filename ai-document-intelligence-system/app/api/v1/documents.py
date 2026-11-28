"""Thin REST endpoints for document upload, status, listing, detail, and soft deletion."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_db_session,
    get_ingestion_service,
    get_redis,
    get_storage_backend,
    require_min_role,
    require_roles,
    resolve_access_scope,
)
from app.core.config import Settings, get_settings
from app.core.redis import (
    RedisClient,
    cache_delete_prefix,
    cache_get_json,
    cache_set_json,
)
from app.core.security import AuthPrincipal
from app.db.models import DocumentStatus, UserRole
from app.repositories.document_repo import DocumentRepository
from app.repositories.exceptions import RecordNotFoundError
from app.repositories.job_repo import JobRepository
from app.schemas.api_requests import ReprocessJobRequest
from app.schemas.api_responses import (
    DocumentDetailResponse,
    DocumentSummaryResponse,
    DocumentUploadResponse,
    JobStatusResponse,
    PaginatedResponse,
)
from app.services.ingestion_service import IngestionService
from app.services.storage import StorageBackend

router = APIRouter()


async def _iter_upload_chunks(upload: UploadFile, chunk_size: int) -> AsyncIterator[bytes]:
    """Stream UploadFile in bounded chunks without buffering the entire file in RAM."""
    while chunk := await upload.read(chunk_size):
        yield chunk


@router.post(
    "/upload",
    response_model=list[DocumentUploadResponse],
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_documents(
    files: list[UploadFile] = File(...),  # noqa: B008
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.OPERATOR)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    ingestion_service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> list[DocumentUploadResponse]:
    """Stream one or more uploaded files to storage, validate, deduplicate, and enqueue."""
    scope = await resolve_access_scope(principal, session)
    idem_cache_key = (
        f"idempotency:upload:{scope.cache_namespace}:{idempotency_key}"
        if idempotency_key
        else None
    )
    if idem_cache_key is not None:
        cached = await cache_get_json(redis, idem_cache_key)
        if cached is not None:
            return [DocumentUploadResponse.model_validate(item) for item in cached]

    responses = await ingestion_service.ingest_batch(
        uploads=[
            (
                upload.filename or "upload.bin",
                _iter_upload_chunks(upload, settings.upload_chunk_size_bytes),
            )
            for upload in files
        ],
        actor=principal.subject,
        scope=scope,
    )

    if idem_cache_key is not None:
        await cache_set_json(
            redis,
            idem_cache_key,
            [item.model_dump(mode="json") for item in responses],
            ttl_seconds=3600,
        )
    return responses


@router.get("", response_model=PaginatedResponse[DocumentSummaryResponse])
async def list_documents(
    status_filter: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    detected_format: Annotated[str | None, Query(alias="format")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> PaginatedResponse[DocumentSummaryResponse]:
    """Return paginated active document metadata scoped to caller boundaries."""
    scope = await resolve_access_scope(principal, session)
    status_key = status_filter.value if status_filter else "all"
    format_key = detected_format or "all"
    cache_key = f"docs:list:{scope.cache_namespace}:{status_key}:{format_key}:{limit}:{offset}"
    cached = await cache_get_json(redis, cache_key)
    if cached is not None:
        return PaginatedResponse[DocumentSummaryResponse].model_validate(cached)

    rows, total = await DocumentRepository(session).list_paginated(
        status=status_filter,
        detected_format=detected_format,
        limit=limit,
        offset=offset,
        scope=scope,
    )
    payload = PaginatedResponse[DocumentSummaryResponse](
        items=[DocumentSummaryResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )
    await cache_set_json(
        redis,
        cache_key,
        payload.model_dump(mode="json"),
        ttl_seconds=settings.redis_cache_ttl_seconds,
    )
    return payload


@router.get("/{document_id}", response_model=DocumentDetailResponse)
async def get_document_detail(
    document_id: UUID,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> DocumentDetailResponse:
    """Return full document detail within caller scope."""
    scope = await resolve_access_scope(principal, session)
    cache_key = f"doc:detail:{document_id}:{scope.cache_namespace}"
    cached = await cache_get_json(redis, cache_key)
    if cached is not None:
        return DocumentDetailResponse.model_validate(cached)

    doc = await DocumentRepository(session).get_detail_by_id(document_id, scope=scope)
    if doc is None:
        raise RecordNotFoundError(f"Document {document_id} not found.")

    detail = DocumentDetailResponse.model_validate(doc)
    await cache_set_json(
        redis,
        cache_key,
        detail.model_dump(mode="json"),
        ttl_seconds=settings.redis_cache_ttl_seconds,
    )
    return detail


@router.get("/{document_id}/status", response_model=JobStatusResponse)
async def get_document_status(
    document_id: UUID,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> JobStatusResponse:
    """Return latest active processing job status for a scoped document."""
    scope = await resolve_access_scope(principal, session)
    job = await JobRepository(session).get_latest_for_document(document_id, scope=scope)
    if job is None:
        raise RecordNotFoundError(f"No processing job found for document {document_id}.")
    return JobStatusResponse.model_validate(job)


@router.post(
    "/{document_id}/reprocess",
    response_model=JobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reprocess_document(
    document_id: UUID,
    payload: ReprocessJobRequest | None = None,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    ingestion_service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
) -> JobStatusResponse:
    """Re-enqueue processing for an existing scoped document."""
    scope = await resolve_access_scope(principal, session)
    body = payload or ReprocessJobRequest()
    job_resp = await ingestion_service.reprocess_document(
        document_id,
        force=body.force,
        actor=principal.subject,
        scope=scope,
    )
    await cache_delete_prefix(redis, f"doc:detail:{document_id}:")
    await cache_delete_prefix(redis, "docs:list:")
    return job_resp


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: UUID,
    principal: AuthPrincipal = Depends(require_roles(UserRole.ADMIN)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    storage: StorageBackend = Depends(get_storage_backend),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
) -> Response:
    """Soft-delete a document while preserving immutable audit logs and clearing caches."""
    scope = await resolve_access_scope(principal, session)
    deleted = await DocumentRepository(session).soft_delete_by_id(
        document_id,
        scope=scope,
        actor=principal.subject,
    )
    await session.commit()
    await storage.delete(deleted.storage_key)
    await cache_delete_prefix(redis, f"doc:detail:{document_id}:")
    await cache_delete_prefix(redis, "docs:list:")
    await cache_delete_prefix(redis, "search:")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
