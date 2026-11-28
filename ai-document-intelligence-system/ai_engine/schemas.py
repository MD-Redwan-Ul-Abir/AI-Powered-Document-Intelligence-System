"""Strict Pydantic v2 JSON schemas with nullable fields to prevent hallucination."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

_CURRENCY_PREFIX_RE = re.compile(r"^(?:[$€£¥৳]|USD|EUR|GBP|BDT)\s*", re.IGNORECASE)
_CURRENCY_SUFFIX_RE = re.compile(r"\s*(?:[$€£¥৳]|USD|EUR|GBP|BDT)$", re.IGNORECASE)
_DECIMAL_FIELD_NAMES: tuple[str, ...] = ("subtotal", "tax", "total")


def _empty_str_to_none(value: Any) -> Any:
    """Coerce blank strings to None so missing values remain explicit nulls."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _strip_currency_and_spaces(raw: str) -> str:
    """Remove surrounding currency symbols/codes and internal spacing around separators."""
    cleaned = raw.strip()
    cleaned = _CURRENCY_PREFIX_RE.sub("", cleaned)
    cleaned = _CURRENCY_SUFFIX_RE.sub("", cleaned)
    return cleaned.replace(" ", "")


def _is_comma_decimal_string(value: Any) -> bool:
    """Return True if a raw string uses a comma as a decimal separator."""
    if not isinstance(value, str):
        return False
    cleaned = _strip_currency_and_spaces(value)
    if "," not in cleaned:
        return False
    if "." in cleaned:
        return cleaned.rfind(",") > cleaned.rfind(".")
    if cleaned.count(",") == 1:
        left, right = cleaned.split(",", 1)
        return len(right) != 3 or not left.lstrip("+-").isdigit()
    return False


def normalize_decimal_input(value: Any) -> Any:
    """Normalize OCR/locale numeric strings (e.g. '200,00', '$1,234.56') before Decimal parsing."""
    if value is None or isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise ValueError("Boolean value cannot be parsed as Decimal.")
    if not isinstance(value, str):
        return value

    cleaned = _strip_currency_and_spaces(value)
    if not cleaned:
        return None

    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            return cleaned.replace(".", "").replace(",", ".")
        return cleaned.replace(",", "")

    if "," in cleaned:
        if cleaned.count(",") > 1:
            return cleaned.replace(",", "")
        left, right = cleaned.split(",", 1)
        if len(right) == 3 and left.lstrip("+-").isdigit():
            return f"{left}{right}"
        return f"{left}.{right}"

    return cleaned


NormalizedDecimal = Annotated[Decimal, BeforeValidator(normalize_decimal_input)]


class LineItem(BaseModel):
    """Single invoice line item with nullable fields and Decimal monetary values."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    description: str | None = None
    quantity: NormalizedDecimal | None = None
    unit_price: NormalizedDecimal | None = None
    amount: NormalizedDecimal | None = None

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
    subtotal: NormalizedDecimal | None = None
    tax: NormalizedDecimal | None = None
    total: NormalizedDecimal | None = None
    line_items: list[LineItem] = Field(default_factory=list)
    uncertain_fields: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def flag_comma_normalized_fields(cls, data: Any) -> Any:
        """Record comma-decimal monetary fields in uncertain_fields for manual verification."""
        if not isinstance(data, dict):
            return data
        flagged: list[str] = list(data.get("uncertain_fields") or [])
        for field_name in _DECIMAL_FIELD_NAMES:
            if _is_comma_decimal_string(data.get(field_name)) and field_name not in flagged:
                flagged.append(field_name)
        if flagged or "uncertain_fields" in data:
            updated = dict(data)
            updated["uncertain_fields"] = flagged
            return updated
        return data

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
