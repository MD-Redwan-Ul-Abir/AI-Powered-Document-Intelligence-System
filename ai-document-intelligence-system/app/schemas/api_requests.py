"""Strict Pydantic v2 request DTOs for auth, corrections, search, reconciliation, and jobs."""

from __future__ import annotations

import re
from datetime import date
from enum import StrEnum
from typing import Any
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ai_engine.schemas import NormalizedDecimal  # noqa: TC001
from app.db.models import DocumentStatus  # noqa: TC001

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SearchMode(StrEnum):
    """Supported search retrieval strategies."""

    KEYWORD = "keyword"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


class LineItemCorrectionInput(BaseModel):
    """Editable line-item DTO with Decimal precision."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    description: str | None = Field(default=None, max_length=1000)
    quantity: NormalizedDecimal | None = None
    unit_price: NormalizedDecimal | None = None
    amount: NormalizedDecimal | None = None


class ManualCorrectionRequest(BaseModel):
    """Payload for applying a human correction with optimistic locking."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_version: int = Field(..., ge=1)
    invoice_number: str | None = Field(default=None, max_length=128)
    invoice_date: str | None = Field(default=None, max_length=64)
    supplier_name: str | None = Field(default=None, max_length=255)
    customer_name: str | None = Field(default=None, max_length=255)
    currency: str | None = Field(default=None, max_length=16)
    subtotal: NormalizedDecimal | None = None
    tax: NormalizedDecimal | None = None
    total: NormalizedDecimal | None = None
    line_items: list[LineItemCorrectionInput] | None = Field(default=None, max_length=500)
    resolution_note: str | None = Field(default=None, max_length=2000)
    reconcile_after_save: bool = False

    @field_validator(
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "currency",
        "resolution_note",
        mode="before",
    )
    @classmethod
    def blank_to_none(cls, value: Any) -> Any:
        """Convert blank strings to None."""
        if isinstance(value, str) and not value.strip():
            return None
        return value


class HybridSearchRequest(BaseModel):
    """Query and filter payload for hybrid keyword + semantic search."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(..., min_length=1, max_length=500)
    mode: SearchMode = SearchMode.HYBRID
    supplier_name: str | None = Field(default=None, max_length=255)
    status: DocumentStatus | None = None
    needs_review: bool | None = None
    date_from: str | None = Field(default=None, max_length=10)
    date_to: str | None = Field(default=None, max_length=10)
    semantic_weight: float = Field(default=0.5, ge=0.0, le=1.0)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)

    @field_validator("supplier_name", "date_from", "date_to", mode="before")
    @classmethod
    def _blank_filter_to_none(cls, value: Any) -> Any:
        """Convert blank optional search filter strings to None."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("date_from", "date_to")
    @classmethod
    def _validate_iso_date(cls, value: str | None) -> str | None:
        """Validate strict YYYY-MM-DD calendar date strings."""
        if value is None:
            return None
        if not _ISO_DATE_RE.match(value):
            raise ValueError("Date filter must use YYYY-MM-DD format.")
        date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def _validate_date_range(self) -> HybridSearchRequest:
        """Ensure date_from does not exceed date_to when both are supplied."""
        if (
            self.date_from is not None
            and self.date_to is not None
            and self.date_from > self.date_to
        ):
            raise ValueError("date_from must not be later than date_to.")
        return self


class ReconcileRunRequest(BaseModel):
    """Parameters for triggering a cross-verification reconciliation run."""

    model_config = ConfigDict(extra="forbid")

    document_ids: list[UUID] | None = Field(default=None, max_length=200)
    include_pdf_to_pdf: bool = True
    include_pdf_to_spreadsheet: bool = True


class ReconciliationReviewRequest(BaseModel):
    """Resolution update for a cross-verification discrepancy."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    needs_manual_review: bool
    resolution_note: str | None = Field(default=None, max_length=2000)


class ReprocessJobRequest(BaseModel):
    """Parameters for retrying or reprocessing a background document job."""

    model_config = ConfigDict(extra="forbid")

    force: bool = False


class LoginRequest(BaseModel):
    """Credentials payload for email/password authentication."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def validate_and_normalize_email(cls, value: str) -> str:
        """Normalize email to lowercase and verify basic format."""
        normalized = value.strip().lower()
        if not _EMAIL_RE.match(normalized):
            raise ValueError("Invalid email address format.")
        return normalized


class RefreshTokenRequest(BaseModel):
    """Payload for rotating a refresh token and minting new credentials."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    refresh_token: str = Field(..., min_length=16, max_length=4096)


class LogoutRequest(BaseModel):
    """Optional refresh token payload to revoke alongside the active access session."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    refresh_token: str | None = Field(default=None, min_length=16, max_length=4096)
