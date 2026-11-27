"""Strict Pydantic v2 JSON schemas with nullable fields to prevent hallucination."""

from __future__ import annotations

from decimal import Decimal  # noqa: TC003
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _empty_str_to_none(value: Any) -> Any:
    """Coerce blank strings to None so missing values remain explicit nulls."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


class LineItem(BaseModel):
    """Single invoice line item with nullable fields and Decimal monetary values."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None

    @field_validator("description", "quantity", "unit_price", "amount", mode="before")
    @classmethod
    def normalize_blank(cls, value: Any) -> Any:
        """Convert blank string inputs to None."""
        return _empty_str_to_none(value)


class ExtractedInvoice(BaseModel):
    """Structured invoice extraction output with zero-hallucination nullable fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    invoice_number: str | None = None
    invoice_date: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    line_items: list[LineItem] = Field(default_factory=list)
    uncertain_fields: list[str] = Field(default_factory=list)

    @field_validator(
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "currency",
        "subtotal",
        "tax",
        "total",
        mode="before",
    )
    @classmethod
    def normalize_blank(cls, value: Any) -> Any:
        """Convert blank string inputs to None."""
        return _empty_str_to_none(value)
