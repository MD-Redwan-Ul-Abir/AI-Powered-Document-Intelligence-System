"""Thin REST endpoints for extracted records, manual corrections, and scoped audit history."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_db_session,
    get_export_service,
    get_review_service,
    require_min_role,
    resolve_access_scope,
)
from app.core.security import AuthPrincipal
from app.db.models import UserRole
from app.repositories.audit_repo import AuditLogRepository
from app.repositories.document_repo import DocumentRepository
from app.repositories.exceptions import RecordNotFoundError
from app.repositories.extraction_repo import ExtractionRepository
from app.schemas.api_requests import ManualCorrectionRequest
from app.schemas.api_responses import (
    AuditLogResponse,
    ExtractionResponse,
    PaginatedResponse,
)
from app.services.export_service import (
    AuditExportFormat,
    DataExportFormat,
    ExportService,
)
from app.services.review_service import ReviewService

router = APIRouter()


@router.get("/extractions/export")
async def export_extractions(
    export_format: Annotated[DataExportFormat, Query(alias="format")] = DataExportFormat.CSV,
    is_valid: Annotated[bool | None, Query()] = None,
    needs_manual_review: Annotated[bool | None, Query()] = None,
    supplier_name: Annotated[str | None, Query()] = None,
    invoice_number: Annotated[str | None, Query()] = None,
    document_id: Annotated[UUID | None, Query()] = None,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    export_service: ExportService = Depends(get_export_service),  # noqa: B008
) -> Response:
    """Download scoped extracted financial invoice records as CSV or JSON."""
    scope = await resolve_access_scope(principal, session)
    artifact = await export_service.export_extractions(
        export_format=export_format,
        is_valid=is_valid,
        needs_manual_review=needs_manual_review,
        supplier_name=supplier_name,
        invoice_number=invoice_number,
        document_id=document_id,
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


@router.get(
    "/extractions",
    response_model=PaginatedResponse[ExtractionResponse],
)
async def list_extractions(
    is_valid: Annotated[bool | None, Query()] = None,
    needs_manual_review: Annotated[bool | None, Query()] = None,
    supplier_name: Annotated[str | None, Query()] = None,
    invoice_number: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> PaginatedResponse[ExtractionResponse]:
    """Return paginated active extracted invoice records within caller scope."""
    scope = await resolve_access_scope(principal, session)
    rows, total = await ExtractionRepository(session).list_paginated(
        is_valid=is_valid,
        needs_manual_review=needs_manual_review,
        supplier_name=supplier_name,
        invoice_number=invoice_number,
        limit=limit,
        offset=offset,
        scope=scope,
    )
    return PaginatedResponse[ExtractionResponse](
        items=[ExtractionResponse.model_validate(item) for item in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/extractions/{extraction_id}/history",
    response_model=list[AuditLogResponse],
)
async def get_extraction_history(
    extraction_id: UUID,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> list[AuditLogResponse]:
    """Return preserved audit log history for an extraction record within caller scope."""
    scope = await resolve_access_scope(principal, session)
    record = await ExtractionRepository(session).get_by_id(extraction_id, scope=scope)
    logs = await AuditLogRepository(session).list_by_extraction(extraction_id, scope=scope)
    if record is None and not logs:
        raise RecordNotFoundError(f"Extraction {extraction_id} not found.")
    return [AuditLogResponse.model_validate(entry) for entry in logs]


@router.get(
    "/documents/{document_id}/extractions",
    response_model=list[ExtractionResponse],
)
async def list_document_extractions(
    document_id: UUID,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.VIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> list[ExtractionResponse]:
    """Return active extracted invoice records for a scoped document."""
    scope = await resolve_access_scope(principal, session)
    doc = await DocumentRepository(session).get_by_id(document_id, scope=scope)
    if doc is None:
        raise RecordNotFoundError(f"Document {document_id} not found.")
    records = await ExtractionRepository(session).list_by_document(document_id, scope=scope)
    return [ExtractionResponse.model_validate(item) for item in records]


@router.patch(
    "/extractions/{extraction_id}",
    response_model=ExtractionResponse,
)
async def correct_extraction(
    extraction_id: UUID,
    payload: ManualCorrectionRequest,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    review_service: ReviewService = Depends(get_review_service),  # noqa: B008
) -> ExtractionResponse:
    """Apply manual corrections with optimistic locking, scope checks, and audit trail."""
    scope = await resolve_access_scope(principal, session)
    return await review_service.apply_correction(
        extraction_id=extraction_id,
        request=payload,
        actor=principal.subject,
        scope=scope,
    )


@router.get(
    "/documents/{document_id}/audit-logs",
    response_model=list[AuditLogResponse],
)
async def list_document_audit_logs(
    document_id: UUID,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> list[AuditLogResponse]:
    """Return preserved chronological audit trail entries for a scoped document."""
    scope = await resolve_access_scope(principal, session)
    doc = await DocumentRepository(session).get_by_id(
        document_id,
        scope=scope,
        include_deleted=True,
    )
    if doc is None:
        raise RecordNotFoundError(f"Document {document_id} not found.")
    logs = await AuditLogRepository(session).list_by_document(document_id, scope=scope)
    return [AuditLogResponse.model_validate(entry) for entry in logs]


@router.get("/documents/{document_id}/audit-logs/export")
async def export_document_audit_logs(
    document_id: UUID,
    export_format: Annotated[
        AuditExportFormat, Query(alias="format")
    ] = AuditExportFormat.JSON,
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    export_service: ExportService = Depends(get_export_service),  # noqa: B008
) -> Response:
    """Download a scoped document audit report in JSON, CSV, or Markdown format."""
    scope = await resolve_access_scope(principal, session)
    artifact = await export_service.export_document_audit_report(
        document_id=document_id,
        export_format=export_format,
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
