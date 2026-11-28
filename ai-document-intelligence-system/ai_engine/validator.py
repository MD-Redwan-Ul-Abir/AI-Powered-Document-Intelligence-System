"""Deterministic Decimal math, missing-field, duplicate, and review-flag validator."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ai_engine.schemas import ExtractedInvoice

DEFAULT_AMOUNT_TOLERANCE = Decimal("0.02")
DEFAULT_MIN_OCR_CONFIDENCE = 75.0
_FUTURE_DATE_GRACE_DAYS = 30
_DATE_FORMATS: tuple[str, ...] = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d")
_REQUIRED_FIELDS: tuple[str, ...] = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "total",
)


class IssueSeverity(StrEnum):
    """Severity level for validation findings."""

    ERROR = "error"
    WARNING = "warning"


class ValidationRuleCode(StrEnum):
    """Deterministic validation rule identifiers."""

    MISSING_FIELD = "MISSING_FIELD"
    INVALID_NUMBER = "INVALID_NUMBER"
    LINE_ITEM_MISMATCH = "LINE_ITEM_MISMATCH"
    TOTAL_MISMATCH = "TOTAL_MISMATCH"
    DUPLICATE_INVOICE = "DUPLICATE_INVOICE"


class ValidationIssue(BaseModel):
    """Single validation discrepancy detected on an extracted invoice."""

    model_config = ConfigDict(frozen=True)

    rule_code: ValidationRuleCode
    severity: IssueSeverity
    field_name: str | None = None
    message: str


class ExistingInvoiceRef(BaseModel):
    """Lightweight reference to an existing invoice for duplicate detection."""

    model_config = ConfigDict(frozen=True)

    document_id: str
    file_hash: str | None = None
    invoice_number: str | None = None
    supplier_name: str | None = None


class ValidationReport(BaseModel):
    """Aggregated validation outcome and manual-review decision."""

    model_config = ConfigDict(frozen=True)

    is_valid: bool
    needs_manual_review: bool
    issues: list[ValidationIssue] = Field(default_factory=list)


def normalize_identifier(value: str | None) -> str | None:
    """Normalize text identifiers for deterministic matching."""
    if value is None:
        return None
    collapsed = " ".join(value.strip().lower().split())
    return collapsed if collapsed else None


def parse_invoice_date(raw_date: str) -> date | None:
    """Parse common date formats into a datetime.date, or return None if invalid."""
    cleaned = raw_date.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _check_missing_fields(invoice: ExtractedInvoice) -> list[ValidationIssue]:
    """Flag required invoice fields that are None."""
    issues: list[ValidationIssue] = []
    for field_name in _REQUIRED_FIELDS:
        if getattr(invoice, field_name) is None:
            issues.append(
                ValidationIssue(
                    rule_code=ValidationRuleCode.MISSING_FIELD,
                    severity=IssueSeverity.ERROR,
                    field_name=field_name,
                    message=f"Required field '{field_name}' is missing.",
                )
            )
    return issues


_DISCOUNT_LINE_KEYWORDS: tuple[str, ...] = (
    "discount",
    "rebate",
    "deduction",
    "allowance",
    "credit",
    "promo",
    "adjustment",
)


def _is_discount_adjustment_line(description: str | None, quantity: Decimal | None) -> bool:
    """Return True when negative line-item pricing represents a labeled discount/credit line."""
    if quantity is not None and quantity < Decimal("0"):
        return False
    desc = (description or "").lower()
    return any(keyword in desc for keyword in _DISCOUNT_LINE_KEYWORDS)


def _check_numbers_and_dates(
    invoice: ExtractedInvoice,
    *,
    is_credit_note: bool,
) -> list[ValidationIssue]:
    """Flag negative monetary values (unless credit note or labeled discount line) and bad dates."""
    issues: list[ValidationIssue] = []
    if not is_credit_note:
        for field_name in ("subtotal", "tax", "total"):
            amount: Decimal | None = getattr(invoice, field_name)
            if amount is not None and amount < Decimal("0"):
                issues.append(
                    ValidationIssue(
                        rule_code=ValidationRuleCode.INVALID_NUMBER,
                        severity=IssueSeverity.ERROR,
                        field_name=field_name,
                        message=f"Field '{field_name}' cannot be negative ({amount}).",
                    )
                )

        for idx, item in enumerate(invoice.line_items, start=1):
            allow_negative_price = _is_discount_adjustment_line(item.description, item.quantity)
            for attr in ("quantity", "unit_price", "amount"):
                val: Decimal | None = getattr(item, attr)
                if val is not None and val < Decimal("0"):
                    if allow_negative_price and attr in ("unit_price", "amount"):
                        continue
                    issues.append(
                        ValidationIssue(
                            rule_code=ValidationRuleCode.INVALID_NUMBER,
                            severity=IssueSeverity.ERROR,
                            field_name=f"line_items[{idx}].{attr}",
                            message=f"Line item {idx} '{attr}' cannot be negative ({val}).",
                        )
                    )

    if invoice.invoice_date is not None:
        parsed = parse_invoice_date(invoice.invoice_date)
        max_allowed = date.today() + timedelta(days=_FUTURE_DATE_GRACE_DAYS)
        if parsed is None:
            issues.append(
                ValidationIssue(
                    rule_code=ValidationRuleCode.INVALID_NUMBER,
                    severity=IssueSeverity.ERROR,
                    field_name="invoice_date",
                    message=f"Unrecognized invoice_date format: '{invoice.invoice_date}'.",
                )
            )
        elif parsed > max_allowed:
            issues.append(
                ValidationIssue(
                    rule_code=ValidationRuleCode.INVALID_NUMBER,
                    severity=IssueSeverity.ERROR,
                    field_name="invoice_date",
                    message=f"Anomalous future invoice_date: {parsed.isoformat()}.",
                )
            )
    return issues


def _check_line_items(
    invoice: ExtractedInvoice,
    *,
    tolerance: Decimal,
) -> list[ValidationIssue]:
    """Verify line-item multiplication and line-item sum against subtotal."""
    issues: list[ValidationIssue] = []
    for idx, item in enumerate(invoice.line_items, start=1):
        if item.quantity is not None and item.unit_price is not None and item.amount is not None:
            expected = item.quantity * item.unit_price
            if abs(expected - item.amount) > tolerance:
                issues.append(
                    ValidationIssue(
                        rule_code=ValidationRuleCode.LINE_ITEM_MISMATCH,
                        severity=IssueSeverity.ERROR,
                        field_name=f"line_items[{idx}].amount",
                        message=(
                            f"Line item {idx} mismatch: {item.quantity} * {item.unit_price} "
                            f"= {expected}, got {item.amount}."
                        ),
                    )
                )

    if invoice.line_items and invoice.subtotal is not None:
        amounts = [item.amount for item in invoice.line_items]
        if all(amt is not None for amt in amounts):
            line_sum = sum((amt for amt in amounts if amt is not None), Decimal("0"))
            if abs(line_sum - invoice.subtotal) > tolerance:
                issues.append(
                    ValidationIssue(
                        rule_code=ValidationRuleCode.LINE_ITEM_MISMATCH,
                        severity=IssueSeverity.ERROR,
                        field_name="subtotal",
                        message=(
                            f"Sum of line items ({line_sum}) does not match "
                            f"subtotal ({invoice.subtotal})."
                        ),
                    )
                )
    return issues


def _check_totals(
    invoice: ExtractedInvoice,
    *,
    tolerance: Decimal,
) -> list[ValidationIssue]:
    """Verify subtotal + tax == total within tolerance when values are present."""
    if invoice.subtotal is None or invoice.total is None:
        return []

    if invoice.tax is not None:
        expected_total = invoice.subtotal + invoice.tax
        if abs(expected_total - invoice.total) > tolerance:
            return [
                ValidationIssue(
                    rule_code=ValidationRuleCode.TOTAL_MISMATCH,
                    severity=IssueSeverity.ERROR,
                    field_name="total",
                    message=(
                        f"Subtotal ({invoice.subtotal}) + Tax ({invoice.tax}) = "
                        f"{expected_total}, does not match Total ({invoice.total})."
                    ),
                )
            ]
    elif abs(invoice.subtotal - invoice.total) > tolerance:
        return [
            ValidationIssue(
                rule_code=ValidationRuleCode.TOTAL_MISMATCH,
                severity=IssueSeverity.WARNING,
                field_name="total",
                message=(
                    f"Subtotal ({invoice.subtotal}) differs from Total ({invoice.total}) "
                    "while tax is missing."
                ),
            )
        ]
    return []


def _check_duplicates(
    invoice: ExtractedInvoice,
    *,
    file_hash: str | None,
    existing_records: Sequence[ExistingInvoiceRef],
) -> list[ValidationIssue]:
    """Detect duplicate documents by file_hash or normalized (supplier, invoice_number)."""
    issues: list[ValidationIssue] = []
    norm_supplier = normalize_identifier(invoice.supplier_name)
    norm_inv_num = normalize_identifier(invoice.invoice_number)

    for existing in existing_records:
        if file_hash is not None and existing.file_hash == file_hash:
            issues.append(
                ValidationIssue(
                    rule_code=ValidationRuleCode.DUPLICATE_INVOICE,
                    severity=IssueSeverity.ERROR,
                    field_name="file_hash",
                    message=f"Exact file hash duplicate of document '{existing.document_id}'.",
                )
            )
            continue

        if (
            norm_supplier is not None
            and norm_inv_num is not None
            and normalize_identifier(existing.supplier_name) == norm_supplier
            and normalize_identifier(existing.invoice_number) == norm_inv_num
        ):
            issues.append(
                ValidationIssue(
                    rule_code=ValidationRuleCode.DUPLICATE_INVOICE,
                    severity=IssueSeverity.ERROR,
                    field_name="invoice_number",
                    message=(
                        f"Duplicate (supplier, invoice_number) matching "
                        f"document '{existing.document_id}'."
                    ),
                )
            )
    return issues


class InvoiceValidator:
    """Stateless, deterministic validator for extracted invoice records."""

    def __init__(
        self,
        *,
        amount_tolerance: Decimal = DEFAULT_AMOUNT_TOLERANCE,
        min_ocr_confidence: float = DEFAULT_MIN_OCR_CONFIDENCE,
    ) -> None:
        """Configure arithmetic tolerance and OCR confidence review threshold."""
        self._tolerance = amount_tolerance
        self._min_ocr_confidence = min_ocr_confidence

    def validate(
        self,
        invoice: ExtractedInvoice,
        *,
        file_hash: str | None = None,
        existing_records: Sequence[ExistingInvoiceRef] = (),
        ocr_confidence: float | None = None,
        is_credit_note: bool = False,
    ) -> ValidationReport:
        """Run all deterministic validation rules and compute review flags."""
        issues: list[ValidationIssue] = []
        issues.extend(_check_missing_fields(invoice))
        issues.extend(_check_numbers_and_dates(invoice, is_credit_note=is_credit_note))
        issues.extend(_check_line_items(invoice, tolerance=self._tolerance))
        issues.extend(_check_totals(invoice, tolerance=self._tolerance))
        issues.extend(
            _check_duplicates(
                invoice,
                file_hash=file_hash,
                existing_records=existing_records,
            )
        )

        has_error = any(issue.severity == IssueSeverity.ERROR for issue in issues)
        low_ocr = ocr_confidence is not None and ocr_confidence < self._min_ocr_confidence
        needs_review = has_error or bool(invoice.uncertain_fields) or low_ocr

        return ValidationReport(
            is_valid=not has_error,
            needs_manual_review=needs_review,
            issues=issues,
        )
