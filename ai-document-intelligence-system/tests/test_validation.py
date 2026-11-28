"""Unit tests for Decimal math validation, duplicate detection, and cross-verification."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from ai_engine.cross_verifier import (
    CrossVerifier,
    DocumentInvoiceRecord,
    ReconciliationStatus,
    SpreadsheetInvoiceRecord,
)
from ai_engine.schemas import ExtractedInvoice, LineItem
from ai_engine.validator import (
    ExistingInvoiceRef,
    InvoiceValidator,
    IssueSeverity,
    ValidationRuleCode,
)
from document_pipeline.spreadsheet_parser import SpreadsheetRow


def _valid_invoice() -> ExtractedInvoice:
    return ExtractedInvoice(
        invoice_number="INV-2026-100",
        invoice_date="2026-11-20",
        supplier_name="Acme Supplies Ltd",
        customer_name="Globex Corp",
        currency="USD",
        subtotal=Decimal("100.00"),
        tax=Decimal("10.00"),
        total=Decimal("110.00"),
        line_items=[
            LineItem(
                description="Widget A",
                quantity=Decimal("2"),
                unit_price=Decimal("30.00"),
                amount=Decimal("60.00"),
            ),
            LineItem(
                description="Widget B",
                quantity=Decimal("1"),
                unit_price=Decimal("40.00"),
                amount=Decimal("40.00"),
            ),
        ],
    )


def test_valid_invoice_passes_without_review() -> None:
    report = InvoiceValidator().validate(_valid_invoice(), ocr_confidence=95.0)
    assert report.is_valid is True
    assert report.needs_manual_review is False
    assert report.issues == []


def test_missing_required_fields_flagged() -> None:
    invoice = ExtractedInvoice(subtotal=Decimal("10.00"))
    report = InvoiceValidator().validate(invoice)
    missing = {
        i.field_name for i in report.issues if i.rule_code == ValidationRuleCode.MISSING_FIELD
    }
    assert missing == {"invoice_number", "invoice_date", "supplier_name", "total"}
    assert report.is_valid is False
    assert report.needs_manual_review is True


def test_negative_amounts_and_future_date_flagged() -> None:
    future_date = (date.today() + timedelta(days=90)).isoformat()
    invoice = ExtractedInvoice(
        invoice_number="INV-NEG",
        invoice_date=future_date,
        supplier_name="Vendor X",
        total=Decimal("-50.00"),
    )
    report = InvoiceValidator().validate(invoice)
    codes = {i.rule_code for i in report.issues}
    assert ValidationRuleCode.INVALID_NUMBER in codes
    assert report.is_valid is False

    credit_report = InvoiceValidator().validate(
        ExtractedInvoice(
            invoice_number="CN-1",
            invoice_date="2026-11-20",
            supplier_name="Vendor X",
            total=Decimal("-50.00"),
        ),
        is_credit_note=True,
    )
    assert credit_report.is_valid is True


def test_trade_discount_line_item_allowed_for_valid_invoice() -> None:
    """Discount line items with negative amount validate cleanly against subtotal."""
    invoice = ExtractedInvoice(
        invoice_number="INV-2026-0842",
        invoice_date="2026-11-28",
        supplier_name="Meghna Enterprise & Supply Ltd.",
        subtotal=Decimal("126500.00"),
        tax=Decimal("12650.00"),
        total=Decimal("139150.00"),
        line_items=[
            LineItem(
                description="Hardware Items",
                quantity=Decimal("1"),
                unit_price=Decimal("128500.00"),
                amount=Decimal("128500.00"),
            ),
            LineItem(
                description="Trade Discount (Bulk / Bundle Discount)",
                quantity=Decimal("1"),
                unit_price=Decimal("-3500.00"),
                amount=Decimal("-3500.00"),
            ),
            LineItem(
                description="Delivery & Handling Charges",
                quantity=Decimal("1"),
                unit_price=Decimal("1500.00"),
                amount=Decimal("1500.00"),
            ),
        ],
    )
    report = InvoiceValidator().validate(invoice)
    assert report.is_valid is True
    assert report.needs_manual_review is False
    assert report.issues == []


def test_line_item_and_total_rounding_tolerance() -> None:
    within_tol = ExtractedInvoice(
        invoice_number="INV-TOL-OK",
        invoice_date="2026-11-20",
        supplier_name="Vendor X",
        subtotal=Decimal("100.01"),
        tax=Decimal("10.00"),
        total=Decimal("110.02"),
        line_items=[
            LineItem(
                description="Item",
                quantity=Decimal("3"),
                unit_price=Decimal("33.33"),
                amount=Decimal("100.00"),
            )
        ],
    )
    ok_report = InvoiceValidator().validate(within_tol)
    assert ok_report.is_valid is True

    beyond_tol = ExtractedInvoice(
        invoice_number="INV-TOL-BAD",
        invoice_date="2026-11-20",
        supplier_name="Vendor X",
        subtotal=Decimal("100.00"),
        tax=Decimal("10.00"),
        total=Decimal("115.00"),
        line_items=[
            LineItem(
                description="Item",
                quantity=Decimal("2"),
                unit_price=Decimal("40.00"),
                amount=Decimal("90.00"),
            )
        ],
    )
    bad_report = InvoiceValidator().validate(beyond_tol)
    codes = {i.rule_code for i in bad_report.issues}
    assert ValidationRuleCode.LINE_ITEM_MISMATCH in codes
    assert ValidationRuleCode.TOTAL_MISMATCH in codes
    assert bad_report.is_valid is False


def test_duplicate_detection_by_hash_and_normalized_key() -> None:
    existing = [
        ExistingInvoiceRef(
            document_id="doc-1",
            file_hash="abc123",
            invoice_number="INV-2026-100",
            supplier_name="Acme Supplies Ltd",
        )
    ]
    hash_dup = InvoiceValidator().validate(
        _valid_invoice(),
        file_hash="abc123",
        existing_records=existing,
    )
    assert any(i.rule_code == ValidationRuleCode.DUPLICATE_INVOICE for i in hash_dup.issues)

    key_dup_invoice = _valid_invoice().model_copy(
        update={"invoice_number": "  inv-2026-100 ", "supplier_name": "ACME   supplies ltd"}
    )
    key_dup = InvoiceValidator().validate(
        key_dup_invoice,
        file_hash="different_hash",
        existing_records=existing,
    )
    assert any(i.rule_code == ValidationRuleCode.DUPLICATE_INVOICE for i in key_dup.issues)


def test_manual_review_triggered_by_uncertain_fields_or_low_ocr() -> None:
    uncertain = _valid_invoice().model_copy(update={"uncertain_fields": ["tax"]})
    r1 = InvoiceValidator().validate(uncertain)
    assert r1.is_valid is True
    assert r1.needs_manual_review is True

    r2 = InvoiceValidator().validate(_valid_invoice(), ocr_confidence=60.0)
    assert r2.is_valid is True
    assert r2.needs_manual_review is True
    assert all(i.severity != IssueSeverity.ERROR for i in r2.issues)


def test_pdf_to_pdf_cross_verification() -> None:
    verifier = CrossVerifier()
    target = DocumentInvoiceRecord(
        document_id="pdf-new",
        source_name="new.pdf",
        invoice=_valid_invoice(),
    )
    matching_pdf = DocumentInvoiceRecord(
        document_id="pdf-old-ok",
        source_name="old_ok.pdf",
        invoice=_valid_invoice(),
    )
    conflicting_pdf = DocumentInvoiceRecord(
        document_id="pdf-old-bad",
        source_name="old_bad.pdf",
        invoice=_valid_invoice().model_copy(
            update={"total": Decimal("125.00"), "invoice_date": "2026-11-25"}
        ),
    )

    results = verifier.verify_pdf_to_pdf(target, [matching_pdf, conflicting_pdf])
    assert len(results) == 2
    assert results[0].status == ReconciliationStatus.MATCHED
    assert results[0].needs_manual_review is False
    assert results[1].status == ReconciliationStatus.PDF_PDF_CONFLICT
    assert results[1].needs_manual_review is True
    assert len(results[1].discrepancies) == 2


def test_pdf_to_spreadsheet_bidirectional_reconciliation() -> None:
    verifier = CrossVerifier()
    pdf_ok = DocumentInvoiceRecord(
        document_id="pdf-1",
        source_name="inv1.pdf",
        invoice=_valid_invoice(),
    )
    pdf_mismatch = DocumentInvoiceRecord(
        document_id="pdf-2",
        source_name="inv2.pdf",
        invoice=_valid_invoice().model_copy(update={"invoice_number": "INV-200"}),
    )
    pdf_orphan = DocumentInvoiceRecord(
        document_id="pdf-3",
        source_name="inv3.pdf",
        invoice=_valid_invoice().model_copy(update={"invoice_number": "INV-300"}),
    )

    row_ok = SpreadsheetInvoiceRecord.from_spreadsheet_row(
        document_id="xlsx-1",
        row=SpreadsheetRow(
            sheet_name="Invoices",
            row_number=2,
            normalized_data={
                "invoice_number": "INV-2026-100",
                "invoice_date": "2026-11-20",
                "supplier_name": "Acme Supplies Ltd",
                "tax": "10.00",
                "total": "$110.00",
            },
            raw_data={},
        ),
    )
    row_amt_bad = SpreadsheetInvoiceRecord.from_spreadsheet_row(
        document_id="xlsx-1",
        row=SpreadsheetRow(
            sheet_name="Invoices",
            row_number=3,
            normalized_data={
                "invoice_number": "INV-200",
                "invoice_date": "2026-11-20",
                "supplier_name": "Acme Supplies Ltd",
                "tax": "10.00",
                "total": "999.00",
            },
            raw_data={},
        ),
    )
    row_orphan = SpreadsheetInvoiceRecord(
        document_id="xlsx-1",
        sheet_name="Invoices",
        row_number=4,
        invoice_number="INV-400",
        total=Decimal("50.00"),
    )

    results = verifier.verify_pdf_to_spreadsheets(
        [pdf_ok, pdf_mismatch, pdf_orphan],
        [row_ok, row_amt_bad, row_orphan],
    )
    assert [r.status for r in results] == [
        ReconciliationStatus.MATCHED,
        ReconciliationStatus.AMOUNT_MISMATCH,
        ReconciliationStatus.MISSING_COUNTERPART,
        ReconciliationStatus.MISSING_COUNTERPART,
    ]
    assert results[0].needs_manual_review is False
    assert results[1].target_provenance == "Invoices!row:3"
    assert results[1].needs_manual_review is True
    assert results[3].target_provenance == "Invoices!row:4"
