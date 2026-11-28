"""Strict Pydantic v2 response DTOs for API endpoints."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from decimal import Decimal  # noqa: TC003
from typing import Any, Generic, TypeVar
from uuid import UUID  # noqa: TC003

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    """Generic paginated response envelope."""

    model_config = ConfigDict(from_attributes=True)

    items: list[T]
    total: int
    limit: int
    offset: int


class LineItemResponse(BaseModel):
    """Serialized line item DTO."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    line_index: int
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None


class ValidationIssueResponse(BaseModel):
    """Serialized validation issue DTO."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    rule_code: str
    severity: str
    field_name: str | None
    message: str
    resolved: bool
    created_at: datetime


class ExtractionResponse(BaseModel):
    """Serialized extracted invoice record DTO."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    record_index: int
    source_location: str | None
    invoice_number: str | None
    invoice_date: str | None
    supplier_name: str | None
    customer_name: str | None
    currency: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    uncertain_fields: list[str]
    is_valid: bool
    needs_manual_review: bool
    is_manually_corrected: bool
    version: int
    line_items: list[LineItemResponse] = Field(default_factory=list)
    validation_issues: list[ValidationIssueResponse] = Field(default_factory=list)
    updated_at: datetime


class JobStatusResponse(BaseModel):
    """Serialized background job status and progress DTO."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    celery_task_id: str | None
    queue_name: str
    status: str
    progress_percent: int
    current_stage: str | None
    attempt_count: int
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AuditLogResponse(BaseModel):
    """Serialized audit trail event DTO."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    extraction_id: UUID | None
    stage: str
    action: str
    actor: str
    details: dict[str, Any]
    created_at: datetime


class DocumentUploadResponse(BaseModel):
    """Response returned upon document ingestion and job queueing."""

    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    job_id: UUID | None
    filename: str
    sha256_hash: str
    detected_format: str
    file_size_bytes: int
    status: str
    queue_name: str | None
    deduplicated: bool


class DocumentSummaryResponse(BaseModel):
    """Lightweight document summary DTO for paginated lists."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    original_filename: str
    detected_format: str
    file_size_bytes: int
    sha256_hash: str
    status: str
    page_count: int | None
    ocr_confidence: float | None
    version: int
    created_at: datetime
    updated_at: datetime


class DocumentDetailResponse(DocumentSummaryResponse):
    """Full document detail including extractions, validation issues, and latest job."""

    mime_type: str
    storage_key: str
    error_message: str | None
    extractions: list[ExtractionResponse] = Field(default_factory=list)
    jobs: list[JobStatusResponse] = Field(default_factory=list)


class ReconciliationItemResponse(BaseModel):
    """Serialized cross-verification discrepancy or match record."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    source_document_id: UUID
    target_document_id: UUID | None
    target_provenance: str | None
    verification_type: str
    status: str
    needs_manual_review: bool
    discrepancies: list[str]
    reviewed_by: str | None
    resolution_note: str | None
    created_at: datetime
    updated_at: datetime


class ReconciliationRunResponse(BaseModel):
    """Summary returned after executing a cross-verification run."""

    run_id: UUID
    status: str = "completed"
    total_checked: int
    matched_count: int
    discrepancy_count: int
    mismatch_count: int = 0
    needs_review_count: int = 0
    requested_document_ids: list[str] = Field(default_factory=list)
    include_pdf_to_pdf: bool = True
    include_pdf_to_spreadsheet: bool = True
    error_summary: str | None = None
    created_at: datetime | None = None
    completed_at: datetime | None = None
    items: list[ReconciliationItemResponse]


class ReconciliationRunSummaryResponse(BaseModel):
    """Persisted batch reconciliation run metadata summary DTO."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    run_id: UUID = Field(validation_alias=AliasChoices("run_id", "id"))
    status: str
    triggered_by: str
    requested_document_ids: list[str] = Field(default_factory=list)
    include_pdf_to_pdf: bool
    include_pdf_to_spreadsheet: bool
    total_checked: int
    matched_count: int
    mismatch_count: int
    needs_review_count: int
    error_summary: str | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class ReconciliationRunDetailResponse(ReconciliationRunSummaryResponse):
    """Full reconciliation run summary paired with scoped verification items."""

    items: list[ReconciliationItemResponse] = Field(default_factory=list)


class SearchHitResponse(BaseModel):
    """Single hybrid search result with score breakdown and provenance."""

    document_id: UUID
    filename: str
    status: str
    detected_format: str
    invoice_number: str | None = None
    invoice_date: str | None = None
    supplier_name: str | None = None
    total: Decimal | None = None
    needs_manual_review: bool = False
    keyword_score: float
    semantic_score: float
    combined_score: float
    snippet: str | None = None


class HybridSearchResponse(BaseModel):
    """Paginated hybrid search results."""

    query: str
    mode: str
    total: int
    limit: int
    offset: int
    cache_hit: bool = False
    items: list[SearchHitResponse]


class DependencyHealth(BaseModel):
    """Individual dependency probe status."""

    status: str
    detail: str | None = None


class HealthProbeResponse(BaseModel):
    """Liveness or readiness probe payload."""

    status: str
    service: str
    version: str
    checks: dict[str, DependencyHealth] = Field(default_factory=dict)


class SystemMetricsSummaryResponse(BaseModel):
    """Aggregated operational counts across documents, jobs, and reviews."""

    total_documents: int
    documents_by_status: dict[str, int]
    total_extractions: int
    pending_review_extractions: int
    total_jobs: int
    jobs_by_status: dict[str, int]
    unresolved_reconciliations: int


class UserProfileResponse(BaseModel):
    """Authenticated user identity and role metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID | None = None
    registration_id: str | None = None
    subject: str
    email: str | None = None
    phone_number: str | None = None
    full_name: str | None = None
    role: str
    tenant_id: UUID | None = None
    manager_id: UUID | None = None
    is_active: bool = True
    is_email_verified: bool = False
    auth_method: str | None = None
    last_login_at: datetime | None = None


class TokenPairResponse(BaseModel):
    """Issued access + rotated refresh token pair with caller profile."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    session_id: UUID
    user: UserProfileResponse


class LogoutResponse(BaseModel):
    """Confirmation payload returned when revoking an active session."""

    revoked: bool = True
    message: str = "Session revoked."


class ForgotPasswordResponse(BaseModel):
    """Safe non-enumerating response returned on forgot-password requests."""

    accepted: bool = True
    message: str
    expires_in_minutes: int
    debug_reset_token: str | None = None


class ResetPasswordResponse(BaseModel):
    """Confirmation returned after consuming a password reset token and revoking sessions."""

    reset: bool = True
    sessions_revoked: int = 0
    message: str = "Password has been reset and existing sessions revoked."


class AdminUserResponse(BaseModel):
    """User record projection exposed exclusively to tenant/platform admins."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    registration_id: str | None = None
    email: str
    phone_number: str | None = None
    full_name: str | None = None
    role: str
    tenant_id: UUID | None = None
    manager_id: UUID | None = None
    is_active: bool
    is_email_verified: bool
    last_login_at: datetime | None = None
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class SecurityAuditLogResponse(BaseModel):
    """Serialized immutable security/admin audit trail entry."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    target_user_id: UUID | None = None
    actor_user_id: UUID | None = None
    actor: str
    tenant_id: UUID | None = None
    action: str
    details: dict[str, Any]
    ip_address: str | None = None
    created_at: datetime
