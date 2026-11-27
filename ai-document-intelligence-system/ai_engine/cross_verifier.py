"""PDF-to-PDF and PDF-to-Excel/CSV cross-verification and reconciliation engine."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from ai_engine.schemas import ExtractedInvoice  # noqa: TC001 — runtime Pydantic field
from ai_engine.validator import (
    DEFAULT_AMOUNT_TOLERANCE,
    normalize_identifier,
    parse_invoice_date,
)
from document_pipeline.spreadsheet_parser import SpreadsheetRow  # noqa: TC001

if TYPE_CHECKING:
    from collections.abc import Sequence


class ReconciliationStatus(StrEnum):
    """Outcome classification for cross-document reconciliation."""

    MATCHED = "matched"
    AMOUNT_MISMATCH = "amount_mismatch"
    DATE_MISMATCH = "date_mismatch"
    MISSING_COUNTERPART = "missing_counterpart"
    PDF_PDF_CONFLICT = "pdf_pdf_conflict"


class DocumentInvoiceRecord(BaseModel):
    """Extracted PDF/image invoice paired with its document identifier."""

    model_config = ConfigDict(frozen=True)

    document_id: str
    source_name: str
    invoice: ExtractedInvoice


class SpreadsheetInvoiceRecord(BaseModel):
    """Normalized invoice record parsed from a spreadsheet row."""

    model_config = ConfigDict(frozen=True)

    document_id: str
    sheet_name: str
    row_number: int
    invoice_number: str | None = None
    invoice_date: str | None = None
    supplier_name: str | None = None
    tax: Decimal | None = None
    total: Decimal | None = None

    @classmethod
    def from_spreadsheet_row(
        cls,
        *,
        document_id: str,
        row: SpreadsheetRow,
    ) -> SpreadsheetInvoiceRecord:
        """Construct a typed record from a parsed SpreadsheetRow."""
        data = row.normalized_data
        return cls(
            document_id=document_id,
            sheet_name=row.sheet_name,
            row_number=row.row_number,
            invoice_number=data.get("invoice_number"),
            invoice_date=data.get("invoice_date"),
            supplier_name=data.get("supplier_name"),
            tax=_safe_decimal(data.get("tax")),
            total=_safe_decimal(data.get("total")),
        )


class CrossVerificationResult(BaseModel):
    """Reconciliation result between two document records."""

    model_config = ConfigDict(frozen=True)

    source_document_id: str
    target_document_id: str | None = None
    target_provenance: str | None = None
    status: ReconciliationStatus
    needs_manual_review: bool
    discrepancies: list[str] = Field(default_factory=list)


def _safe_decimal(raw_value: str | None) -> Decimal | None:
    """Parse a string into Decimal after stripping common currency symbols/commas."""
    if raw_value is None:
        return None
    cleaned = raw_value.strip().replace(",", "").lstrip("$€£¥")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _dates_equal(raw_a: str | None, raw_b: str | None) -> bool:
    """Compare two date strings semantically when parseable, else normalized text."""
    if raw_a is None or raw_b is None:
        return raw_a is None and raw_b is None
    parsed_a = parse_invoice_date(raw_a)
    parsed_b = parse_invoice_date(raw_b)
    if parsed_a is not None and parsed_b is not None:
        return parsed_a == parsed_b
    return normalize_identifier(raw_a) == normalize_identifier(raw_b)


def _amounts_differ(a: Decimal | None, b: Decimal | None, tolerance: Decimal) -> bool:
    """Return True when both amounts are present and differ beyond tolerance."""
    if a is None or b is None:
        return False
    return abs(a - b) > tolerance


def _pdf_records_match_key(a: ExtractedInvoice, b: ExtractedInvoice) -> bool:
    """Match two PDF invoices by invoice_number, or fallback to supplier + date."""
    inv_a = normalize_identifier(a.invoice_number)
    inv_b = normalize_identifier(b.invoice_number)
    if inv_a is not None and inv_b is not None:
        return inv_a == inv_b

    sup_a = normalize_identifier(a.supplier_name)
    sup_b = normalize_identifier(b.supplier_name)
    return (
        sup_a is not None
        and sup_a == sup_b
        and a.invoice_date is not None
        and _dates_equal(a.invoice_date, b.invoice_date)
    )


def _sheet_matches_pdf(
    pdf: ExtractedInvoice,
    sheet: SpreadsheetInvoiceRecord,
    *,
    tolerance: Decimal,
) -> bool:
    """Match a PDF invoice to a spreadsheet row by invoice_number or supplier+date+total."""
    inv_pdf = normalize_identifier(pdf.invoice_number)
    inv_sheet = normalize_identifier(sheet.invoice_number)
    if inv_pdf is not None and inv_sheet is not None:
        return inv_pdf == inv_sheet

    sup_pdf = normalize_identifier(pdf.supplier_name)
    sup_sheet = normalize_identifier(sheet.supplier_name)
    return (
        sup_pdf is not None
        and sup_pdf == sup_sheet
        and pdf.invoice_date is not None
        and _dates_equal(pdf.invoice_date, sheet.invoice_date)
        and pdf.total is not None
        and sheet.total is not None
        and not _amounts_differ(pdf.total, sheet.total, tolerance)
    )


class CrossVerifier:
    """Stateless reconciliation engine for PDF-to-PDF and PDF-to-Spreadsheet checks."""

    def __init__(self, *, amount_tolerance: Decimal = DEFAULT_AMOUNT_TOLERANCE) -> None:
        """Configure monetary comparison tolerance."""
        self._tolerance = amount_tolerance

    def verify_pdf_to_pdf(
        self,
        target: DocumentInvoiceRecord,
        existing_pdfs: Sequence[DocumentInvoiceRecord],
    ) -> list[CrossVerificationResult]:
        """Compare a target PDF/image invoice against existing PDF/image records."""
        results: list[CrossVerificationResult] = []
        for candidate in existing_pdfs:
            if candidate.document_id == target.document_id:
                continue
            if not _pdf_records_match_key(target.invoice, candidate.invoice):
                continue

            discrepancies = self._compare_pdf_pair(target.invoice, candidate.invoice)
            status = (
                ReconciliationStatus.PDF_PDF_CONFLICT
                if discrepancies
                else ReconciliationStatus.MATCHED
            )
            results.append(
                CrossVerificationResult(
                    source_document_id=target.document_id,
                    target_document_id=candidate.document_id,
                    target_provenance=candidate.source_name,
                    status=status,
                    needs_manual_review=bool(discrepancies),
                    discrepancies=discrepancies,
                )
            )
        return results

    def verify_pdf_to_spreadsheets(
        self,
        pdf_records: Sequence[DocumentInvoiceRecord],
        sheet_records: Sequence[SpreadsheetInvoiceRecord],
    ) -> list[CrossVerificationResult]:
        """Reconcile PDF/image invoices against spreadsheet rows bidirectionally."""
        results: list[CrossVerificationResult] = []
        matched_sheet_indices: set[int] = set()

        for pdf_rec in pdf_records:
            matched_idx = self._find_matching_sheet_index(pdf_rec.invoice, sheet_records)
            if matched_idx is None:
                results.append(
                    CrossVerificationResult(
                        source_document_id=pdf_rec.document_id,
                        target_document_id=None,
                        target_provenance=None,
                        status=ReconciliationStatus.MISSING_COUNTERPART,
                        needs_manual_review=True,
                        discrepancies=["No matching spreadsheet row found for PDF invoice."],
                    )
                )
                continue

            matched_sheet_indices.add(matched_idx)
            sheet_rec = sheet_records[matched_idx]
            results.append(self._reconcile_pdf_with_sheet(pdf_rec, sheet_rec))

        for idx, sheet_rec in enumerate(sheet_records):
            if idx not in matched_sheet_indices:
                results.append(
                    CrossVerificationResult(
                        source_document_id=sheet_rec.document_id,
                        target_document_id=None,
                        target_provenance=f"{sheet_rec.sheet_name}!row:{sheet_rec.row_number}",
                        status=ReconciliationStatus.MISSING_COUNTERPART,
                        needs_manual_review=True,
                        discrepancies=[
                            "Spreadsheet row "
                            f"({sheet_rec.sheet_name} row {sheet_rec.row_number}) "
                            "has no matching PDF invoice."
                        ],
                    )
                )
        return results

    def _compare_pdf_pair(
        self,
        source: ExtractedInvoice,
        other: ExtractedInvoice,
    ) -> list[str]:
        """Return discrepancy descriptions between two matched PDF invoices."""
        discrepancies: list[str] = []
        if _amounts_differ(source.total, other.total, self._tolerance):
            discrepancies.append(f"Total differs: {source.total} vs {other.total}.")
        if _amounts_differ(source.tax, other.tax, self._tolerance):
            discrepancies.append(f"Tax differs: {source.tax} vs {other.tax}.")
        if (
            source.invoice_date is not None
            and other.invoice_date is not None
            and not _dates_equal(source.invoice_date, other.invoice_date)
        ):
            discrepancies.append(
                f"Invoice date differs: {source.invoice_date} vs {other.invoice_date}."
            )
        return discrepancies

    def _find_matching_sheet_index(
        self,
        pdf_invoice: ExtractedInvoice,
        sheet_records: Sequence[SpreadsheetInvoiceRecord],
    ) -> int | None:
        """Find the index of the first matching spreadsheet row."""
        for idx, sheet_rec in enumerate(sheet_records):
            if _sheet_matches_pdf(pdf_invoice, sheet_rec, tolerance=self._tolerance):
                return idx
        return None

    def _reconcile_pdf_with_sheet(
        self,
        pdf_rec: DocumentInvoiceRecord,
        sheet_rec: SpreadsheetInvoiceRecord,
    ) -> CrossVerificationResult:
        """Compare a matched PDF invoice and spreadsheet row for discrepancies."""
        discrepancies: list[str] = []
        amount_mismatch = False
        date_mismatch = False

        if _amounts_differ(pdf_rec.invoice.total, sheet_rec.total, self._tolerance):
            amount_mismatch = True
            discrepancies.append(
                f"Total mismatch: PDF={pdf_rec.invoice.total} vs Sheet={sheet_rec.total}."
            )
        if _amounts_differ(pdf_rec.invoice.tax, sheet_rec.tax, self._tolerance):
            amount_mismatch = True
            discrepancies.append(
                f"Tax mismatch: PDF={pdf_rec.invoice.tax} vs Sheet={sheet_rec.tax}."
            )
        if (
            pdf_rec.invoice.invoice_date is not None
            and sheet_rec.invoice_date is not None
            and not _dates_equal(pdf_rec.invoice.invoice_date, sheet_rec.invoice_date)
        ):
            date_mismatch = True
            discrepancies.append(
                f"Date mismatch: PDF={pdf_rec.invoice.invoice_date} "
                f"vs Sheet={sheet_rec.invoice_date}."
            )

        if amount_mismatch:
            status = ReconciliationStatus.AMOUNT_MISMATCH
        elif date_mismatch:
            status = ReconciliationStatus.DATE_MISMATCH
        else:
            status = ReconciliationStatus.MATCHED

        return CrossVerificationResult(
            source_document_id=pdf_rec.document_id,
            target_document_id=sheet_rec.document_id,
            target_provenance=f"{sheet_rec.sheet_name}!row:{sheet_rec.row_number}",
            status=status,
            needs_manual_review=bool(discrepancies),
            discrepancies=discrepancies,
        )
