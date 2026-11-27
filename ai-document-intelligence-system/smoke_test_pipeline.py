"""Standalone smoke test verifying document_pipeline and ai_engine end to end."""

from __future__ import annotations

import logging
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fitz  # type: ignore[import-untyped]
import numpy as np
import openpyxl  # type: ignore[import-untyped]
from PIL import Image, ImageDraw, ImageFont

from ai_engine.extractor import ExtractorConfig, InvoiceExtractor
from document_pipeline.exceptions import CorruptedFileError
from document_pipeline.image_ocr import ImageOCRProcessor
from document_pipeline.ingestion_guard import DocumentFormat, validate_ingested_file
from document_pipeline.pdf_processor import PageSourceType, PDFProcessor
from document_pipeline.spreadsheet_parser import SpreadsheetParser

if TYPE_CHECKING:
    from ai_engine.schemas import ExtractedInvoice

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)


class MockLLMClient:
    """Mock LLM client returning deterministic structured output with explicit nulls."""

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[ExtractedInvoice],
        model_name: str,
        temperature: float,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Return a mock invoice payload preserving null for missing fields."""
        assert temperature == 0.0
        assert "return null" in system_prompt.lower()
        assert "DOCUMENT TEXT START" in user_prompt
        return {
            "invoice_number": "INV-2026-001",
            "invoice_date": "2026-11-26",
            "supplier_name": "Acme Supplies Ltd",
            "customer_name": None,
            "currency": "USD",
            "subtotal": "100.00",
            "tax": None,
            "total": "100.00",
            "line_items": [
                {
                    "description": "Cloud Hosting",
                    "quantity": "2",
                    "unit_price": "50.00",
                    "amount": "100.00",
                }
            ],
            "uncertain_fields": ["customer_name", "tax"],
        }


def _create_digital_pdf(target: Path) -> None:
    """Create a synthetic digital PDF with extractable text."""
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72),
        "INVOICE INV-2026-001\nSupplier: Acme Supplies Ltd\nSubtotal: 100.00 USD\nTotal: 100.00",
    )
    doc.save(str(target))
    doc.close()


def _create_noisy_image(target: Path) -> None:
    """Create a small noisy scan-like PNG image for OCR testing."""
    img = Image.new("RGB", (480, 140), color=(245, 245, 245))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    draw.text((20, 35), "INVOICE INV-2026-002", fill=(15, 15, 15), font=font)
    draw.text((20, 75), "TOTAL USD 250.00", fill=(15, 15, 15), font=font)

    arr = np.asarray(img, dtype=np.int16)
    rng = np.random.default_rng(seed=42)
    noise = rng.integers(-12, 13, size=arr.shape, dtype=np.int16)
    noisy = np.clip(arr + noise, 0, 255).astype(np.uint8)
    Image.fromarray(noisy).save(target, format="PNG")


def _create_multi_sheet_xlsx(target: Path) -> None:
    """Create a multi-sheet XLSX workbook with aliased columns and empty rows."""
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Invoices"
    ws1.append(["Invoice No", "Vendor", "Grand Total", "Currency"])
    ws1.append(["INV-100", "Globex Corp", "500.00", "USD"])
    ws1.append([None, None, None, None])
    ws1.append(["INV-101", "Initech", "750.50", "EUR"])

    ws2 = wb.create_sheet(title="LineItems")
    ws2.append(["Inv Number", "Item Description", "Qty", "Price"])
    ws2.append(["INV-100", "Consulting", "5", "100.00"])
    wb.save(target)
    wb.close()


def _create_csv_file(target: Path) -> None:
    """Create a sample CSV file with aliased headers."""
    target.write_text(
        "bill_no,supplier,total_amount,curr\nINV-200,Soylent Corp,120.00,USD\n",
        encoding="utf-8",
    )


def _create_corrupted_pdf(target: Path) -> None:
    """Create a corrupted file claiming to be a PDF."""
    target.write_bytes(b"NOT_A_VALID_PDF_BINARY_GARBAGE_00112233")


def run_smoke_tests() -> None:
    """Execute end-to-end smoke checks across ingestion, parsing, OCR, and extraction."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        base = Path(tmp_dir)

        pdf_path = base / "digital_invoice.pdf"
        _create_digital_pdf(pdf_path)
        pdf_meta = validate_ingested_file(pdf_path)
        assert pdf_meta.detected_format == DocumentFormat.PDF
        pages = PDFProcessor().process_pdf(pdf_path)
        assert len(pages) == 1
        assert pages[0].source_type == PageSourceType.DIGITAL
        assert pages[0].ocr_confidence is None
        logger.info("Digital PDF check passed", extra={"page_count": len(pages)})

        img_path = base / "noisy_scan.png"
        _create_noisy_image(img_path)
        img_meta = validate_ingested_file(img_path)
        assert img_meta.detected_format == DocumentFormat.PNG
        ocr_res = ImageOCRProcessor().extract_text_from_image(img_path)
        assert ocr_res.frame_count == 1
        assert len(ocr_res.text) > 0
        logger.info("Noisy image OCR check passed", extra={"confidence": ocr_res.confidence})

        xlsx_path = base / "ledger.xlsx"
        _create_multi_sheet_xlsx(xlsx_path)
        xlsx_meta = validate_ingested_file(xlsx_path)
        assert xlsx_meta.detected_format == DocumentFormat.XLSX
        xlsx_res = SpreadsheetParser().parse(xlsx_path)
        assert xlsx_res.sheet_names == ["Invoices", "LineItems"]
        assert len(xlsx_res.rows) == 3
        assert xlsx_res.rows[0].sheet_name == "Invoices"
        assert xlsx_res.rows[0].row_number == 2
        assert xlsx_res.rows[0].normalized_data["invoice_number"] == "INV-100"
        assert xlsx_res.rows[1].row_number == 4
        logger.info("Multi-sheet XLSX check passed", extra={"rows": len(xlsx_res.rows)})

        csv_path = base / "invoices.csv"
        _create_csv_file(csv_path)
        csv_meta = validate_ingested_file(csv_path)
        assert csv_meta.detected_format == DocumentFormat.CSV
        csv_res = SpreadsheetParser().parse(csv_path)
        assert len(csv_res.rows) == 1
        assert csv_res.rows[0].normalized_data["total"] == "120.00"
        logger.info("CSV check passed", extra={"rows": len(csv_res.rows)})

        bad_pdf_path = base / "corrupted.pdf"
        _create_corrupted_pdf(bad_pdf_path)
        try:
            validate_ingested_file(bad_pdf_path)
            raise AssertionError("Expected CorruptedFileError for corrupted PDF")
        except CorruptedFileError as exc:
            logger.info("Corrupted file cleanly rejected", extra={"error": str(exc)})

        extractor = InvoiceExtractor(
            llm_client=MockLLMClient(),
            config=ExtractorConfig(temperature=0.0, max_retries=2),
        )
        extracted = extractor.extract(pages[0].text)
        assert len(extracted) == 1
        invoice = extracted[0]
        assert invoice.invoice_number == "INV-2026-001"
        assert invoice.customer_name is None
        assert invoice.tax is None
        assert invoice.subtotal == Decimal("100.00")
        assert invoice.total == Decimal("100.00")
        assert invoice.uncertain_fields == ["customer_name", "tax"]
        logger.info("Structured extraction check passed", extra={"invoice": invoice.invoice_number})


if __name__ == "__main__":
    run_smoke_tests()
