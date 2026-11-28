"""Pipeline orchestrator connecting document_pipeline, ai_engine, and persistence."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from ai_engine.extractor import ExtractorConfig, InvoiceExtractor, LLMClientProtocol
from ai_engine.schemas import ExtractedInvoice, LineItem
from ai_engine.validator import InvoiceValidator, ValidationReport
from app.core.logging import sanitize_error_message
from app.core.redis import cache_delete_prefix
from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import (
    Document,
    DocumentStatus,
    ExtractionRecord,
    JobStatus,
    LineItemRecord,
    ValidationIssueRecord,
)
from app.repositories.audit_repo import AuditLogRepository
from app.repositories.document_repo import DocumentRepository
from app.repositories.exceptions import RecordNotFoundError
from app.repositories.extraction_repo import ExtractionRepository
from app.repositories.job_repo import JobRepository
from document_pipeline.image_ocr import ImageOCRProcessor
from document_pipeline.ingestion_guard import DocumentFormat
from document_pipeline.pdf_processor import PDFProcessor
from document_pipeline.spreadsheet_parser import SpreadsheetParser

if TYPE_CHECKING:
    from decimal import Decimal
    from pathlib import Path
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import Settings
    from app.core.redis import RedisClient
    from app.services.llm_clients import EmbeddingProvider
    from app.services.storage import StorageBackend

logger = logging.getLogger(__name__)

_MAX_RAW_TEXT_CHARS = 500_000
_DOCUMENT_FORMATS = (
    DocumentFormat.PDF.value,
    DocumentFormat.JPEG.value,
    DocumentFormat.PNG.value,
    DocumentFormat.TIFF.value,
)
_SPREADSHEET_FORMATS = (
    DocumentFormat.XLSX.value,
    DocumentFormat.XLS.value,
    DocumentFormat.CSV.value,
)


def _decimal_from_str(raw: str | None) -> Decimal | None:
    """Safely convert a normalized spreadsheet cell string to Decimal."""
    if raw is None:
        return None
    try:
        return ExtractedInvoice.model_validate({"total": raw}).total
    except Exception:
        return None


def _build_orm_extraction(
    *,
    document_id: UUID,
    owner_id: UUID | None,
    tenant_id: UUID | None,
    record_index: int,
    source_location: str,
    invoice: ExtractedInvoice,
    report: ValidationReport,
) -> ExtractionRecord:
    """Convert ExtractedInvoice and ValidationReport into ORM entities."""
    line_items = [
        LineItemRecord(
            line_index=idx,
            description=item.description,
            quantity=item.quantity,
            unit_price=item.unit_price,
            amount=item.amount,
        )
        for idx, item in enumerate(invoice.line_items, start=1)
    ]
    issues = [
        ValidationIssueRecord(
            document_id=document_id,
            rule_code=issue.rule_code.value,
            severity=issue.severity.value,
            field_name=issue.field_name,
            message=issue.message,
            resolved=False,
        )
        for issue in report.issues
    ]
    return ExtractionRecord(
        document_id=document_id,
        owner_id=owner_id,
        tenant_id=tenant_id,
        record_index=record_index,
        source_location=source_location,
        invoice_number=invoice.invoice_number,
        invoice_date=invoice.invoice_date,
        supplier_name=invoice.supplier_name,
        customer_name=invoice.customer_name,
        currency=invoice.currency,
        subtotal=invoice.subtotal,
        tax=invoice.tax,
        total=invoice.total,
        uncertain_fields=list(invoice.uncertain_fields),
        is_valid=report.is_valid,
        needs_manual_review=report.needs_manual_review,
        line_items=line_items,
        validation_issues=issues,
    )


class PipelineRunner:
    """Orchestrates parsing, OCR, LLM extraction, validation, and embedding storage."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        storage: StorageBackend,
        settings: Settings,
        llm_client: LLMClientProtocol | None,
        embedding_provider: EmbeddingProvider,
        redis: RedisClient | None = None,
    ) -> None:
        """Initialize pipeline runner with injectable connectors and repositories."""
        self._session = session
        self._storage = storage
        self._settings = settings
        self._llm_client = llm_client
        self._embedding_provider = embedding_provider
        self._redis = redis
        self._doc_repo = DocumentRepository(session)
        self._ext_repo = ExtractionRepository(session)
        self._job_repo = JobRepository(session)
        self._audit_repo = AuditLogRepository(session)

    async def process_document(self, *, document_id: UUID, job_id: UUID) -> DocumentStatus:
        """Execute full document processing pipeline with progress updates."""
        doc = await self._doc_repo.get_by_id(document_id)
        if doc is None:
            raise RecordNotFoundError(f"Document {document_id} not found.")

        await self._job_repo.update_progress(
            job_id,
            status=JobStatus.RUNNING,
            progress_percent=10,
            current_stage="parsing",
            increment_attempt=True,
        )
        await self._doc_repo.update_status_with_lock(
            doc.id,
            expected_version=doc.version,
            new_status=DocumentStatus.PROCESSING,
        )
        await self._session.commit()

        try:
            file_path = await self._storage.resolve_path(doc.storage_key)
            raw_text, page_count, avg_conf, extracted_pairs = await self._extract_by_format(
                doc=doc,
                file_path=file_path,
                job_id=job_id,
            )

            if self._llm_client is None and doc.detected_format in _DOCUMENT_FORMATS:
                logger.warning(
                    "No usable LLM API key configured; skipping AI structured extraction",
                    extra={"document_id": str(doc.id)},
                )
                await self._audit_repo.append(
                    document_id=doc.id,
                    owner_id=doc.owner_id,
                    tenant_id=doc.tenant_id,
                    stage="extraction",
                    action="llm_skipped_no_api_key",
                    details={"reason": "No valid GEMINI_API_KEY or OPENAI_API_KEY configured"},
                )

            await self._job_repo.update_progress(
                job_id,
                status=JobStatus.RUNNING,
                progress_percent=75,
                current_stage="validating",
            )
            validator = InvoiceValidator(min_ocr_confidence=self._settings.min_ocr_confidence)
            peer_formats = (
                _SPREADSHEET_FORMATS
                if doc.detected_format in _SPREADSHEET_FORMATS
                else _DOCUMENT_FORMATS
            )
            ref_scope = self._build_document_validation_scope(doc)
            existing_refs = await self._ext_repo.list_existing_invoice_refs(
                exclude_document_id=doc.id,
                detected_formats=peer_formats,
                scope=ref_scope,
            )

            orm_records: list[ExtractionRecord] = []
            any_review = False
            for idx, (location, invoice, page_conf) in enumerate(extracted_pairs, start=1):
                report = validator.validate(
                    invoice,
                    file_hash=doc.sha256_hash if idx == 1 else None,
                    existing_records=existing_refs,
                    ocr_confidence=page_conf,
                )
                any_review = any_review or report.needs_manual_review
                orm_records.append(
                    _build_orm_extraction(
                        document_id=doc.id,
                        owner_id=doc.owner_id,
                        tenant_id=doc.tenant_id,
                        record_index=idx,
                        source_location=location,
                        invoice=invoice,
                        report=report,
                    )
                )

            await self._ext_repo.replace_document_extractions(doc.id, orm_records)

            await self._job_repo.update_progress(
                job_id,
                status=JobStatus.RUNNING,
                progress_percent=90,
                current_stage="embedding",
            )
            embedding_input = self._build_embedding_text(doc.filename, raw_text, orm_records)
            embedding = await self._embedding_provider.embed_text(embedding_input)

            final_status = DocumentStatus.NEEDS_REVIEW if any_review else DocumentStatus.COMPLETED
            await self._doc_repo.update_processing_results(
                doc.id,
                status=final_status,
                page_count=page_count,
                ocr_confidence=avg_conf,
                raw_text=raw_text[:_MAX_RAW_TEXT_CHARS] if raw_text else None,
                embedding=embedding,
                error_message=None,
            )
            await self._job_repo.update_progress(
                job_id,
                status=JobStatus.COMPLETED,
                progress_percent=100,
                current_stage="completed",
            )
            await self._audit_repo.append(
                document_id=doc.id,
                owner_id=doc.owner_id,
                tenant_id=doc.tenant_id,
                stage="pipeline",
                action="processing_completed",
                details={
                    "status": final_status.value,
                    "extraction_count": len(orm_records),
                    "page_count": page_count,
                },
            )
            await self._session.commit()
            await self._invalidate_caches(doc.id)
            return final_status
        except Exception as exc:
            await self._session.rollback()
            await self._record_failure(
                doc_id=doc.id,
                job_id=job_id,
                error=sanitize_error_message(exc),
            )
            raise

    async def _extract_by_format(
        self,
        *,
        doc: Document,
        file_path: Path,
        job_id: UUID,
    ) -> tuple[str, int | None, float | None, list[tuple[str, ExtractedInvoice, float | None]]]:
        """Dispatch file to PDF, OCR, or Spreadsheet processor and extract invoices."""
        fmt = DocumentFormat(doc.detected_format)
        if fmt == DocumentFormat.PDF:
            return await self._process_pdf(file_path=file_path, job_id=job_id)
        if fmt in (DocumentFormat.JPEG, DocumentFormat.PNG, DocumentFormat.TIFF):
            return await self._process_image(file_path=file_path, job_id=job_id)
        return await self._process_spreadsheet(file_path=file_path, job_id=job_id)

    async def _process_pdf(
        self,
        *,
        file_path: Path,
        job_id: UUID,
    ) -> tuple[str, int, float | None, list[tuple[str, ExtractedInvoice, float | None]]]:
        """Stream PDF pages cleanly and extract structured records per page."""

        def _run_pdf_sync() -> tuple[
            str, int, float | None, list[tuple[str, ExtractedInvoice, float | None]]
        ]:
            processor = PDFProcessor(
                min_digital_text_chars=self._settings.min_digital_text_chars,
                ocr_dpi=self._settings.ocr_dpi,
            )
            extractor = self._build_extractor()
            text_parts: list[str] = []
            ocr_confs: list[float] = []
            extracted: list[tuple[str, ExtractedInvoice, float | None]] = []
            page_count = 0

            for page in processor.stream_pages(file_path):
                page_count = page.page_number
                if page.ocr_confidence is not None:
                    ocr_confs.append(page.ocr_confidence)
                if sum(len(p) for p in text_parts) < _MAX_RAW_TEXT_CHARS:
                    text_parts.append(page.text)

                if extractor is not None and page.text.strip():
                    invoices = extractor.extract(page.text, ocr_confidence=page.ocr_confidence)
                    for inv in invoices:
                        extracted.append((f"page:{page.page_number}", inv, page.ocr_confidence))

            avg_conf = round(sum(ocr_confs) / len(ocr_confs), 2) if ocr_confs else None
            return "\n\n".join(text_parts), page_count, avg_conf, extracted

        result = await asyncio.to_thread(_run_pdf_sync)
        await self._job_repo.update_progress(
            job_id,
            status=JobStatus.RUNNING,
            progress_percent=60,
            current_stage="extracting",
        )
        return result

    async def _process_image(
        self,
        *,
        file_path: Path,
        job_id: UUID,
    ) -> tuple[str, int, float, list[tuple[str, ExtractedInvoice, float | None]]]:
        """Run OpenCV preprocessing + OCR on an image and extract structured invoice."""

        def _run_image_sync() -> tuple[
            str, int, float, list[tuple[str, ExtractedInvoice, float | None]]
        ]:
            ocr_res = ImageOCRProcessor().extract_text_from_image(file_path)
            extractor = self._build_extractor()
            extracted: list[tuple[str, ExtractedInvoice, float | None]] = []
            if extractor is not None and ocr_res.text.strip():
                for inv in extractor.extract(ocr_res.text, ocr_confidence=ocr_res.confidence):
                    extracted.append(("image:1", inv, ocr_res.confidence))
            return ocr_res.text, ocr_res.frame_count, ocr_res.confidence, extracted

        result = await asyncio.to_thread(_run_image_sync)
        await self._job_repo.update_progress(
            job_id,
            status=JobStatus.RUNNING,
            progress_percent=50,
            current_stage="extracting",
        )
        return result

    async def _process_spreadsheet(
        self,
        *,
        file_path: Path,
        job_id: UUID,
    ) -> tuple[str, int, None, list[tuple[str, ExtractedInvoice, float | None]]]:
        """Parse multi-sheet Excel or CSV files into structured ExtractionRecords."""
        parsed = await asyncio.to_thread(SpreadsheetParser().parse, file_path)
        await self._job_repo.update_progress(
            job_id,
            status=JobStatus.RUNNING,
            progress_percent=55,
            current_stage="extracting",
        )
        text_lines: list[str] = []
        extracted: list[tuple[str, ExtractedInvoice, float | None]] = []
        for row in parsed.rows:
            data = row.normalized_data
            text_lines.append(" | ".join(f"{k}:{v}" for k, v in data.items() if v is not None))
            if data.get("invoice_number") is not None or data.get("total") is not None:
                inv = ExtractedInvoice(
                    invoice_number=data.get("invoice_number"),
                    invoice_date=data.get("invoice_date"),
                    supplier_name=data.get("supplier_name"),
                    customer_name=data.get("customer_name"),
                    currency=data.get("currency"),
                    subtotal=_decimal_from_str(data.get("subtotal")),
                    tax=_decimal_from_str(data.get("tax")),
                    total=_decimal_from_str(data.get("total")),
                    line_items=(
                        [
                            LineItem(
                                description=data.get("description"),
                                quantity=_decimal_from_str(data.get("quantity")),
                                unit_price=_decimal_from_str(data.get("unit_price")),
                                amount=_decimal_from_str(data.get("amount")),
                            )
                        ]
                        if data.get("description") is not None
                        else []
                    ),
                )
                extracted.append((f"{row.sheet_name}!row:{row.row_number}", inv, None))

        return "\n".join(text_lines), len(parsed.sheet_names), None, extracted

    def _build_extractor(self) -> InvoiceExtractor | None:
        """Build InvoiceExtractor when an LLM client is injected/available."""
        if self._llm_client is None:
            return None
        return InvoiceExtractor(
            llm_client=self._llm_client,
            config=ExtractorConfig(
                model_name=self._settings.llm_model_name,
                fallback_model_name=self._settings.llm_fallback_model_name,
                temperature=self._settings.llm_temperature,
                timeout_seconds=self._settings.llm_timeout_seconds,
                max_retries=self._settings.llm_max_retries,
            ),
        )

    def _build_embedding_text(
        self,
        filename: str,
        raw_text: str,
        records: list[ExtractionRecord],
    ) -> str:
        """Assemble concise searchable summary text for embedding generation."""
        header_tokens = [filename]
        for rec in records[:20]:
            for val in (rec.invoice_number, rec.supplier_name, rec.customer_name, rec.currency):
                if val:
                    header_tokens.append(val)
        return f"{' '.join(header_tokens)}\n{raw_text[:4000]}"

    async def _record_failure(self, *, doc_id: UUID, job_id: UUID, error: str) -> None:
        """Persist sanitized failure state cleanly on document, job, and audit trail."""
        safe_error = sanitize_error_message(error)
        doc = await self._doc_repo.get_by_id(doc_id)
        if doc is not None:
            await self._doc_repo.update_processing_results(
                doc_id,
                status=DocumentStatus.FAILED,
                page_count=doc.page_count,
                ocr_confidence=doc.ocr_confidence,
                raw_text=doc.raw_text,
                embedding=doc.embedding,
                error_message=safe_error,
            )
        await self._job_repo.update_progress(
            job_id,
            status=JobStatus.FAILED,
            progress_percent=100,
            current_stage="failed",
            error_message=safe_error,
        )
        await self._audit_repo.append(
            document_id=doc_id,
            owner_id=doc.owner_id if doc is not None else None,
            tenant_id=doc.tenant_id if doc is not None else None,
            stage="pipeline",
            action="processing_failed",
            details={"error": safe_error},
        )
        await self._session.commit()
        await self._invalidate_caches(doc_id)

    def _build_document_validation_scope(self, doc: Document) -> AccessScope:
        """Scope duplicate-invoice checks to the document's tenant/owner boundary."""
        if doc.tenant_id is not None:
            return AccessScope(
                allow_all=False,
                restrict_tenant=True,
                tenant_id=doc.tenant_id,
                allowed_owner_ids=None,
                actor_user_id=doc.owner_id,
            )
        if doc.owner_id is not None:
            return AccessScope(
                allow_all=False,
                restrict_tenant=True,
                tenant_id=None,
                allowed_owner_ids=frozenset({doc.owner_id}),
                actor_user_id=doc.owner_id,
            )
        return build_unrestricted_scope()

    async def _invalidate_caches(self, doc_id: UUID) -> None:
        """Invalidate scoped document detail, list, and search caches in Redis."""
        if self._redis is None:
            return
        await cache_delete_prefix(self._redis, f"doc:detail:{doc_id}:")
        await cache_delete_prefix(self._redis, "docs:list:")
        await cache_delete_prefix(self._redis, "search:")
