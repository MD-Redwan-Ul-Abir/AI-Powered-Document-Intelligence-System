"""Standalone CLI to manually test ingestion, OCR, extraction, validation, and reconciliation."""

from __future__ import annotations

import json
import logging
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dotenv import load_dotenv

from ai_engine.cross_verifier import (
    CrossVerificationResult,
    CrossVerifier,
    DocumentInvoiceRecord,
    SpreadsheetInvoiceRecord,
)
from ai_engine.extractor import (
    ExtractionError,
    ExtractorConfig,
    InvoiceExtractor,
    LLMClientProtocol,
    TransientLLMError,
)
from ai_engine.validator import ExistingInvoiceRef, InvoiceValidator, ValidationReport
from document_pipeline.exceptions import CorruptedFileError, DocumentProcessingError
from document_pipeline.image_ocr import ImageOCRProcessor
from document_pipeline.ingestion_guard import IngestedFileMetadata, validate_ingested_file
from document_pipeline.pdf_processor import PDFProcessor
from document_pipeline.spreadsheet_parser import SpreadsheetParser, SpreadsheetParseResult

if TYPE_CHECKING:
    from ai_engine.schemas import ExtractedInvoice

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)

_TEST_FILENAMES: tuple[str, ...] = (
    "sample_invoices.pdf",
    "accounting_ledger.xlsx",
    "scanned_receipt_tilted.png",
    "vendor_export_semicolon.csv",
    "corrupted_fake.pdf",
)
_PLACEHOLDER_MARKERS: tuple[str, ...] = ("paste-your-", "your-api-key", "changeme")


def _emit(line: str = "") -> None:
    """Write a line to stdout without using print()."""
    sys.stdout.write(f"{line}\n")


def _emit_header(title: str) -> None:
    """Write a formatted section banner to stdout."""
    bar = "=" * 72
    _emit(f"\n{bar}\n{title}\n{bar}")


def _load_environment(project_root: Path) -> None:
    """Load variables from .env in project_root or current working directory."""
    candidates = (project_root / ".env", Path.cwd() / ".env")
    for env_path in candidates:
        if env_path.is_file():
            load_dotenv(dotenv_path=env_path, override=True)
            _emit(f"[ENV] Loaded environment variables from: {env_path}")
            return
    _emit("[ENV] No .env file found; using existing process environment variables.")


def _find_test_files(project_root: Path) -> dict[str, Path]:
    """Locate manual test files across standard candidate directories."""
    search_dirs = (
        project_root / "manual_test_files",
        project_root,
        project_root / "ai_document_intelligence_system",
        project_root / "evaluation" / "datasets",
        Path.cwd() / "manual_test_files",
        Path.cwd(),
    )
    found: dict[str, Path] = {}
    for filename in _TEST_FILENAMES:
        for directory in search_dirs:
            candidate = directory / filename
            if candidate.is_file():
                found[filename] = candidate.resolve()
                break
    return found


def _is_usable_key(raw_value: str | None) -> bool:
    """Return True when an API key is non-empty and not a template placeholder."""
    if not raw_value:
        return False
    cleaned = raw_value.strip()
    if not cleaned:
        return False
    lowered = cleaned.lower()
    return not any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


class GeminiRESTClient:
    """Minimal REST client for Gemini structured JSON extraction."""

    def __init__(self, api_key: str) -> None:
        """Store API key for authenticated Gemini generateContent calls."""
        self._api_key = api_key

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[ExtractedInvoice],
        model_name: str,
        temperature: float,
        timeout_seconds: float,
    ) -> str:
        """Send a structured JSON extraction request to Gemini."""
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={self._api_key}"
        )
        schema_json = json.dumps(response_schema.model_json_schema())
        enriched_user = f"{user_prompt}\n\nTarget JSON Schema:\n{schema_json}"
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": enriched_user}]}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        return _post_json(url, payload=payload, headers={}, timeout_seconds=timeout_seconds)


class OpenAIRESTClient:
    """Minimal REST client for OpenAI structured JSON extraction."""

    def __init__(self, api_key: str) -> None:
        """Store API key for authenticated OpenAI chat completions calls."""
        self._api_key = api_key

    def extract_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[ExtractedInvoice],
        model_name: str,
        temperature: float,
        timeout_seconds: float,
    ) -> str:
        """Send a JSON-object extraction request to OpenAI Chat Completions."""
        url = "https://api.openai.com/v1/chat/completions"
        schema_json = json.dumps(response_schema.model_json_schema())
        payload = {
            "model": model_name,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": f"{system_prompt}\nJSON Schema:\n{schema_json}"},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        raw = _post_json(url, payload=payload, headers=headers, timeout_seconds=timeout_seconds)
        parsed: dict[str, Any] = json.loads(raw)
        return str(parsed["choices"][0]["message"]["content"])


def _post_json(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_seconds: float,
) -> str:
    """Execute an HTTP POST JSON request and map errors to domain exceptions."""
    req_headers = {"Content-Type": "application/json", **headers}
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=req_headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            body_text = str(response.read().decode("utf-8"))
            parsed: dict[str, Any] = json.loads(body_text)
            if "candidates" in parsed:
                return str(parsed["candidates"][0]["content"]["parts"][0]["text"])
            return body_text
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        if exc.code in (429, 500, 502, 503, 504):
            raise TransientLLMError(f"LLM API HTTP {exc.code}: {detail}") from exc
        raise ExtractionError(f"LLM API HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise TransientLLMError(f"Network error contacting LLM API: {exc.reason}") from exc


def _build_llm_client() -> tuple[LLMClientProtocol | None, str, str | None]:
    """Select an available LLM client, primary model, and optional fallback model."""
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if _is_usable_key(gemini_key) and gemini_key is not None:
        model = os.environ.get("LLM_MODEL_NAME", "gemini-4-hydrogen")
        fallback = (
            os.environ.get("LLM_FALLBACK_MODEL_NAME", "gemini-3.5-flash-lite").strip() or None
        )
        return GeminiRESTClient(gemini_key.strip()), model, fallback

    openai_key = os.environ.get("OPENAI_API_KEY")
    if _is_usable_key(openai_key) and openai_key is not None:
        fallback = os.environ.get("LLM_FALLBACK_MODEL_NAME")
        return OpenAIRESTClient(openai_key.strip()), "gpt-4o-mini", fallback

    return None, os.environ.get("LLM_MODEL_NAME", "gemini-4-hydrogen"), None


def _print_invoice(label: str, invoice: ExtractedInvoice) -> None:
    """Display extracted invoice fields, explicit None values, and Decimal totals."""
    _emit(f"  [{label}]")
    _emit(f"    invoice_number  : {invoice.invoice_number!r}")
    _emit(f"    invoice_date    : {invoice.invoice_date!r}")
    _emit(f"    supplier_name   : {invoice.supplier_name!r}")
    _emit(f"    customer_name   : {invoice.customer_name!r}")
    _emit(f"    currency        : {invoice.currency!r}")
    _emit(f"    subtotal        : {invoice.subtotal!r}")
    _emit(f"    tax             : {invoice.tax!r}")
    _emit(f"    total           : {invoice.total!r}")
    _emit(f"    uncertain_fields: {invoice.uncertain_fields}")
    _emit(f"    line_items ({len(invoice.line_items)}):")
    for idx, item in enumerate(invoice.line_items, start=1):
        _emit(
            f"      {idx}. desc={item.description!r} | qty={item.quantity!r} "
            f"| unit={item.unit_price!r} | amt={item.amount!r}"
        )


def _print_validation(label: str, report: ValidationReport) -> None:
    """Display validation status, review flag, and individual issues."""
    _emit(
        f"  [Validation: {label}] is_valid={report.is_valid} "
        f"| needs_manual_review={report.needs_manual_review}"
    )
    if not report.issues:
        _emit("    No validation issues detected.")
        return
    for issue in report.issues:
        _emit(
            f"    - [{issue.severity.value.upper()}] {issue.rule_code.value} "
            f"(field={issue.field_name}): {issue.message}"
        )


def _check_corrupted_file(file_path: Path) -> None:
    """Verify ingestion_guard cleanly rejects corrupted_fake.pdf."""
    _emit_header(f"1. CORRUPTED FILE CHECK: {file_path.name}")
    try:
        validate_ingested_file(file_path)
        _emit("  [UNEXPECTED] Corrupted file passed ingestion guard!")
    except CorruptedFileError as exc:
        _emit(f"  [PASS] CorruptedFileError raised cleanly: {exc}")


def _extract_and_validate_segment(
    *,
    doc_id: str,
    source_name: str,
    text: str,
    meta: IngestedFileMetadata,
    ocr_confidence: float | None,
    extractor: InvoiceExtractor | None,
    validator: InvoiceValidator,
    existing_refs: list[ExistingInvoiceRef],
) -> DocumentInvoiceRecord | None:
    """Run AI extraction and validation on a single document or PDF page."""
    if extractor is None:
        _emit(f"  [SKIPPED EXTRACTION: {source_name}] No valid GEMINI_API_KEY / OPENAI_API_KEY.")
        return None

    try:
        invoices = extractor.extract(text, ocr_confidence=ocr_confidence)
    except (ExtractionError, DocumentProcessingError) as exc:
        logger.error("Extraction failed", extra={"source": source_name, "error": str(exc)})
        _emit(f"  [EXTRACTION ERROR: {source_name}] {exc}")
        return None

    if not invoices:
        _emit(f"  [NO INVOICE EXTRACTED: {source_name}]")
        return None

    invoice = invoices[0]
    _print_invoice(source_name, invoice)
    report = validator.validate(
        invoice,
        file_hash=meta.sha256_hash if doc_id.endswith("p1") or "p" not in doc_id else None,
        existing_records=existing_refs,
        ocr_confidence=ocr_confidence,
    )
    _print_validation(source_name, report)
    existing_refs.append(
        ExistingInvoiceRef(
            document_id=doc_id,
            file_hash=meta.sha256_hash,
            invoice_number=invoice.invoice_number,
            supplier_name=invoice.supplier_name,
        )
    )
    return DocumentInvoiceRecord(document_id=doc_id, source_name=source_name, invoice=invoice)


def _process_pdf_and_image(
    files: dict[str, Path],
    extractor: InvoiceExtractor | None,
    validator: InvoiceValidator,
) -> list[DocumentInvoiceRecord]:
    """Ingest, OCR/parse, extract, and validate PDF and image test files."""
    records: list[DocumentInvoiceRecord] = []
    existing_refs: list[ExistingInvoiceRef] = []

    if "sample_invoices.pdf" in files:
        pdf_path = files["sample_invoices.pdf"]
        _emit_header(f"2. PDF PIPELINE & EXTRACTION: {pdf_path.name}")
        pdf_meta = validate_ingested_file(pdf_path)
        _emit(
            f"  Validated: format={pdf_meta.detected_format.value}, "
            f"size={pdf_meta.file_size_bytes}B, sha256={pdf_meta.sha256_hash[:12]}..."
        )
        for page in PDFProcessor().stream_pages(pdf_path):
            _emit(
                f"  Page {page.page_number}: source={page.source_type.value}, "
                f"chars={len(page.text)}, ocr_conf={page.ocr_confidence}"
            )
            rec = _extract_and_validate_segment(
                doc_id=f"pdf_p{page.page_number}",
                source_name=f"{pdf_path.name}#page{page.page_number}",
                text=page.text,
                meta=pdf_meta,
                ocr_confidence=page.ocr_confidence,
                extractor=extractor,
                validator=validator,
                existing_refs=existing_refs,
            )
            if rec is not None:
                records.append(rec)

    if "scanned_receipt_tilted.png" in files:
        img_path = files["scanned_receipt_tilted.png"]
        _emit_header(f"3. IMAGE OCR & EXTRACTION: {img_path.name}")
        img_meta = validate_ingested_file(img_path)
        ocr_result = ImageOCRProcessor().extract_text_from_image(img_path)
        _emit(
            f"  Validated: format={img_meta.detected_format.value}, "
            f"frames={ocr_result.frame_count}, ocr_conf={ocr_result.confidence}"
        )
        _emit(f"  OCR Text Preview: {ocr_result.text!r}")
        rec = _extract_and_validate_segment(
            doc_id="img_receipt",
            source_name=img_path.name,
            text=ocr_result.text,
            meta=img_meta,
            ocr_confidence=ocr_result.confidence,
            extractor=extractor,
            validator=validator,
            existing_refs=existing_refs,
        )
        if rec is not None:
            records.append(rec)

    return records


def _parse_spreadsheets(files: dict[str, Path]) -> dict[str, list[SpreadsheetInvoiceRecord]]:
    """Validate and parse Excel and CSV files into SpreadsheetInvoiceRecord lists."""
    parser = SpreadsheetParser()
    parsed_by_file: dict[str, list[SpreadsheetInvoiceRecord]] = {}

    for filename in ("accounting_ledger.xlsx", "vendor_export_semicolon.csv"):
        if filename not in files:
            continue
        path = files[filename]
        _emit_header(f"4. SPREADSHEET PARSING: {path.name}")
        meta = validate_ingested_file(path)
        parsed: SpreadsheetParseResult = parser.parse(path)
        _emit(
            f"  Validated: format={meta.detected_format.value}, "
            f"sheets={parsed.sheet_names}, rows={len(parsed.rows)}"
        )
        invoice_rows: list[SpreadsheetInvoiceRecord] = []
        for row in parsed.rows:
            _emit(f"  ({row.sheet_name} row {row.row_number}) -> {row.normalized_data}")
            if (
                row.normalized_data.get("invoice_number") is not None
                or row.normalized_data.get("total") is not None
            ):
                invoice_rows.append(
                    SpreadsheetInvoiceRecord.from_spreadsheet_row(
                        document_id=path.name,
                        row=row,
                    )
                )
        parsed_by_file[filename] = invoice_rows

    return parsed_by_file


def _print_reconciliation(title: str, results: list[CrossVerificationResult]) -> None:
    """Print cross-verification outcomes grouped cleanly."""
    _emit(f"\n  --- {title} ---")
    if not results:
        _emit("    No matching or reconcilable pairs found.")
        return
    for res in results:
        _emit(
            f"    [{res.status.value.upper()}] src={res.source_document_id} "
            f"-> target={res.target_document_id or 'N/A'} "
            f"(provenance={res.target_provenance or 'N/A'}) "
            f"| needs_manual_review={res.needs_manual_review}"
        )
        for msg in res.discrepancies:
            _emit(f"      * {msg}")


def _run_cross_verification(
    doc_records: list[DocumentInvoiceRecord],
    sheet_records_by_file: dict[str, list[SpreadsheetInvoiceRecord]],
) -> None:
    """Execute PDF-to-PDF and PDF-to-Spreadsheet cross-verification."""
    _emit_header("5. CROSS-VERIFICATION & RECONCILIATION")
    if not doc_records:
        _emit("  [SKIPPED] No extracted PDF/image invoice records available to reconcile.")
        return

    verifier = CrossVerifier()
    for doc_rec in doc_records:
        pdf_conflicts = verifier.verify_pdf_to_pdf(doc_rec, doc_records)
        _print_reconciliation(f"PDF-to-PDF for {doc_rec.source_name}", pdf_conflicts)

    for sheet_filename, sheet_recs in sheet_records_by_file.items():
        reconciled = verifier.verify_pdf_to_spreadsheets(doc_records, sheet_recs)
        _print_reconciliation(f"PDF/Image vs {sheet_filename}", reconciled)


def main() -> int:
    """Run the end-to-end manual verification CLI workflow."""
    project_root = Path(__file__).resolve().parent
    _load_environment(project_root)

    files = _find_test_files(project_root)
    missing = [name for name in _TEST_FILENAMES if name not in files]
    _emit(f"[FILES] Found {len(files)}/{len(_TEST_FILENAMES)} test files.")
    for name, path in files.items():
        _emit(f"  - {name}: {path}")
    if missing:
        _emit(f"  [WARNING] Missing test files: {missing}")

    llm_client, model_name, fallback_model = _build_llm_client()
    extractor: InvoiceExtractor | None = None
    if llm_client is None:
        _emit(
            "[LLM] No valid GEMINI_API_KEY or OPENAI_API_KEY configured in .env. "
            "LLM extraction will be skipped."
        )
    else:
        timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", "30"))
        retries = int(os.environ.get("LLM_MAX_RETRIES", "5"))
        _emit(
            f"[LLM] Configured live extraction with model='{model_name}' "
            f"(fallback='{fallback_model}', max_retries={retries})."
        )
        extractor = InvoiceExtractor(
            llm_client=llm_client,
            config=ExtractorConfig(
                model_name=model_name,
                fallback_model_name=fallback_model,
                temperature=0.0,
                timeout_seconds=timeout,
                max_retries=retries,
            ),
        )

    if "corrupted_fake.pdf" in files:
        _check_corrupted_file(files["corrupted_fake.pdf"])

    validator = InvoiceValidator()
    doc_records = _process_pdf_and_image(files, extractor, validator)
    sheet_records = _parse_spreadsheets(files)
    _run_cross_verification(doc_records, sheet_records)
    _emit("\nManual verification run completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
