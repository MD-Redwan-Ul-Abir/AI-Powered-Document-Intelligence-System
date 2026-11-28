"""Manual correction, audit logging, re-validation, and scoped cross-verification services."""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from ai_engine.cross_verifier import (
    CrossVerifier,
    DocumentInvoiceRecord,
    SpreadsheetInvoiceRecord,
)
from ai_engine.schemas import ExtractedInvoice, LineItem
from ai_engine.validator import InvoiceValidator
from app.core.redis import cache_delete_prefix
from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import (
    Document,
    DocumentStatus,
    ExtractionRecord,
    LineItemRecord,
    ReconciliationRecord,
    ValidationIssueRecord,
    VerificationType,
)
from app.repositories.audit_repo import AuditLogRepository
from app.repositories.document_repo import DocumentRepository
from app.repositories.exceptions import RecordNotFoundError
from app.repositories.extraction_repo import ExtractionRepository
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.schemas.api_responses import (
    ExtractionResponse,
    ReconciliationItemResponse,
    ReconciliationRunResponse,
)
from document_pipeline.ingestion_guard import DocumentFormat

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import Settings
    from app.core.redis import RedisClient
    from app.schemas.api_requests import (
        ManualCorrectionRequest,
        ReconcileRunRequest,
        ReconciliationReviewRequest,
    )

logger = logging.getLogger(__name__)

_SPREADSHEET_FORMATS = frozenset(
    {DocumentFormat.XLSX.value, DocumentFormat.XLS.value, DocumentFormat.CSV.value}
)
_DOCUMENT_FORMATS = frozenset(
    {
        DocumentFormat.PDF.value,
        DocumentFormat.JPEG.value,
        DocumentFormat.PNG.value,
        DocumentFormat.TIFF.value,
    }
)


def _to_extracted_invoice(
    extraction: ExtractionRecord,
    request: ManualCorrectionRequest,
) -> tuple[ExtractedInvoice, list[LineItemRecord] | None]:
    """Merge correction payload onto existing ExtractionRecord values."""
    fields_set = request.model_fields_set
    if request.line_items is not None:
        line_items = [
            LineItem(
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                amount=item.amount,
            )
            for item in request.line_items
        ]
        new_line_records: list[LineItemRecord] | None = [
            LineItemRecord(
                extraction_id=extraction.id,
                line_index=idx,
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                amount=item.amount,
            )
            for idx, item in enumerate(request.line_items, start=1)
        ]
    else:
        line_items = [
            LineItem(
                description=li.description,
                quantity=li.quantity,
                unit_price=li.unit_price,
                amount=li.amount,
            )
            for li in extraction.line_items
        ]
        new_line_records = None

    invoice = ExtractedInvoice(
        invoice_number=(
            request.invoice_number if "invoice_number" in fields_set else extraction.invoice_number
        ),
        invoice_date=(
            request.invoice_date if "invoice_date" in fields_set else extraction.invoice_date
        ),
        supplier_name=(
            request.supplier_name if "supplier_name" in fields_set else extraction.supplier_name
        ),
        customer_name=(
            request.customer_name if "customer_name" in fields_set else extraction.customer_name
        ),
        currency=request.currency if "currency" in fields_set else extraction.currency,
        subtotal=request.subtotal if "subtotal" in fields_set else extraction.subtotal,
        tax=request.tax if "tax" in fields_set else extraction.tax,
        total=request.total if "total" in fields_set else extraction.total,
        line_items=line_items,
        uncertain_fields=[],
    )
    return invoice, new_line_records


class ReviewService:
    """Handles manual extraction corrections, audit trail, and scoped re-validation."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings,
        redis: RedisClient | None = None,
    ) -> None:
        """Inject DB session, application settings, and optional Redis cache."""
        self._session = session
        self._settings = settings
        self._redis = redis
        self._doc_repo = DocumentRepository(session)
        self._ext_repo = ExtractionRepository(session)
        self._audit_repo = AuditLogRepository(session)

    async def apply_correction(
        self,
        *,
        extraction_id: uuid.UUID,
        request: ManualCorrectionRequest,
        actor: str = "reviewer",
        scope: AccessScope | None = None,
    ) -> ExtractionResponse:
        """Apply correction with optimistic locking, scoped re-validation, and audit trail."""
        eff_scope = scope or build_unrestricted_scope()
        existing = await self._ext_repo.get_by_id(extraction_id, scope=eff_scope)
        if existing is None:
            raise RecordNotFoundError(f"Extraction {extraction_id} not found.")

        doc = await self._doc_repo.get_by_id(existing.document_id, scope=eff_scope)
        if doc is None:
            raise RecordNotFoundError(f"Document {existing.document_id} not found.")

        corrected_invoice, new_line_records = _to_extracted_invoice(existing, request)
        validator = InvoiceValidator(min_ocr_confidence=self._settings.min_ocr_confidence)
        peer_formats = (
            tuple(_SPREADSHEET_FORMATS)
            if doc.detected_format in _SPREADSHEET_FORMATS
            else tuple(_DOCUMENT_FORMATS)
        )
        existing_refs = await self._ext_repo.list_existing_invoice_refs(
            exclude_document_id=doc.id,
            detected_formats=peer_formats,
            scope=eff_scope,
        )
        report = validator.validate(
            corrected_invoice,
            file_hash=None,
            existing_records=existing_refs,
            ocr_confidence=None,
        )

        new_issues = [
            ValidationIssueRecord(
                document_id=doc.id,
                extraction_id=existing.id,
                rule_code=issue.rule_code.value,
                severity=issue.severity.value,
                field_name=issue.field_name,
                message=issue.message,
                resolved=False,
            )
            for issue in report.issues
        ]
        updates: dict[str, Any] = {
            "invoice_number": corrected_invoice.invoice_number,
            "invoice_date": corrected_invoice.invoice_date,
            "supplier_name": corrected_invoice.supplier_name,
            "customer_name": corrected_invoice.customer_name,
            "currency": corrected_invoice.currency,
            "subtotal": corrected_invoice.subtotal,
            "tax": corrected_invoice.tax,
            "total": corrected_invoice.total,
            "uncertain_fields": [],
            "is_valid": report.is_valid,
            "needs_manual_review": report.needs_manual_review,
        }

        updated = await self._ext_repo.apply_correction_with_lock(
            extraction_id,
            expected_version=request.expected_version,
            updates=updates,
            new_line_items=new_line_records,
            new_issues=new_issues,
            scope=eff_scope,
        )
        all_exts = await self._ext_repo.list_by_document(doc.id, scope=eff_scope)
        doc_needs_review = any(ext.needs_manual_review for ext in all_exts)
        await self._doc_repo.update_status_with_lock(
            doc.id,
            expected_version=doc.version,
            new_status=(
                DocumentStatus.NEEDS_REVIEW if doc_needs_review else DocumentStatus.COMPLETED
            ),
            scope=eff_scope,
        )
        await self._audit_repo.append(
            document_id=doc.id,
            extraction_id=updated.id,
            owner_id=doc.owner_id,
            tenant_id=doc.tenant_id,
            stage="manual_review",
            action="extraction_corrected",
            actor=actor,
            details={
                "expected_version": request.expected_version,
                "new_version": updated.version,
                "resolution_note": request.resolution_note,
                "is_valid": report.is_valid,
                "needs_manual_review": report.needs_manual_review,
            },
        )
        await self._session.commit()

        if request.reconcile_after_save:
            recon_service = ReconciliationService(
                session=self._session,
                redis=self._redis,
            )
            await recon_service.run_reconciliation(
                document_ids=None,
                include_pdf_to_pdf=True,
                include_pdf_to_spreadsheet=True,
                actor=actor,
                scope=eff_scope,
            )

        if self._redis is not None:
            await cache_delete_prefix(self._redis, f"doc:detail:{doc.id}:")
            await cache_delete_prefix(self._redis, "docs:list:")
            await cache_delete_prefix(self._redis, "search:")

        return ExtractionResponse.model_validate(updated)


class ReconciliationService:
    """Runs isolated PDF-to-PDF and PDF-to-Spreadsheet cross-verification across documents."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        redis: RedisClient | None = None,
    ) -> None:
        """Inject DB session and optional Redis cache."""
        self._session = session
        self._redis = redis
        self._doc_repo = DocumentRepository(session)
        self._recon_repo = ReconciliationRepository(session)
        self._audit_repo = AuditLogRepository(session)

    async def run_from_request(
        self,
        request: ReconcileRunRequest,
        *,
        actor: str = "api",
        scope: AccessScope | None = None,
    ) -> ReconciliationRunResponse:
        """Execute reconciliation from API request DTO within caller AccessScope."""
        return await self.run_reconciliation(
            document_ids=request.document_ids,
            include_pdf_to_pdf=request.include_pdf_to_pdf,
            include_pdf_to_spreadsheet=request.include_pdf_to_spreadsheet,
            actor=actor,
            scope=scope,
        )

    async def run_reconciliation(
        self,
        *,
        document_ids: list[uuid.UUID] | None,
        include_pdf_to_pdf: bool,
        include_pdf_to_spreadsheet: bool,
        actor: str = "system",
        scope: AccessScope | None = None,
    ) -> ReconciliationRunResponse:
        """Reconcile stored documents strictly within caller/tenant boundaries."""
        eff_scope = scope or build_unrestricted_scope()
        if document_ids:
            await self._doc_repo.verify_ids_in_scope(document_ids, scope=eff_scope)

        docs = await self._doc_repo.list_all_completed(
            document_ids=document_ids,
            scope=eff_scope,
        )

        # Partition by tenant_id so cross-tenant comparisons never occur even in global admin runs
        docs_by_tenant: dict[uuid.UUID | None, list[Document]] = defaultdict(list)
        doc_by_id: dict[str, Document] = {}
        for doc in docs:
            docs_by_tenant[doc.tenant_id].append(doc)
            doc_by_id[str(doc.id)] = doc

        verifier = CrossVerifier()
        run_id = uuid.uuid4()
        orm_items: list[ReconciliationRecord] = []

        for tenant_id, tenant_docs in docs_by_tenant.items():
            pdf_records: list[DocumentInvoiceRecord] = []
            sheet_records: list[SpreadsheetInvoiceRecord] = []

            for doc in tenant_docs:
                is_sheet = doc.detected_format in _SPREADSHEET_FORMATS
                for ext in doc.extractions:
                    if ext.deleted_at is not None:
                        continue
                    if is_sheet:
                        sheet_name, row_num = _parse_sheet_location(ext.source_location)
                        sheet_records.append(
                            SpreadsheetInvoiceRecord(
                                document_id=str(doc.id),
                                sheet_name=sheet_name,
                                row_number=row_num,
                                invoice_number=ext.invoice_number,
                                invoice_date=ext.invoice_date,
                                supplier_name=ext.supplier_name,
                                tax=ext.tax,
                                total=ext.total,
                            )
                        )
                    else:
                        pdf_records.append(
                            DocumentInvoiceRecord(
                                document_id=str(doc.id),
                                source_name=(
                                    f"{doc.filename}#{ext.source_location or ext.record_index}"
                                ),
                                invoice=ExtractedInvoice(
                                    invoice_number=ext.invoice_number,
                                    invoice_date=ext.invoice_date,
                                    supplier_name=ext.supplier_name,
                                    customer_name=ext.customer_name,
                                    currency=ext.currency,
                                    subtotal=ext.subtotal,
                                    tax=ext.tax,
                                    total=ext.total,
                                    uncertain_fields=list(ext.uncertain_fields),
                                ),
                            )
                        )

            if include_pdf_to_pdf and len(pdf_records) >= 2:
                seen_pairs: set[tuple[str, str]] = set()
                for pdf_rec in pdf_records:
                    for res in verifier.verify_pdf_to_pdf(pdf_rec, pdf_records):
                        if res.target_document_id is None:
                            continue
                        pair = tuple(sorted((res.source_document_id, res.target_document_id)))
                        if (pair[0], pair[1]) in seen_pairs:
                            continue
                        seen_pairs.add((pair[0], pair[1]))
                        source_doc = doc_by_id.get(res.source_document_id)
                        orm_items.append(
                            ReconciliationRecord(
                                run_id=run_id,
                                owner_id=(
                                    source_doc.owner_id
                                    if source_doc is not None
                                    else eff_scope.actor_user_id
                                ),
                                tenant_id=tenant_id,
                                source_document_id=uuid.UUID(res.source_document_id),
                                target_document_id=uuid.UUID(res.target_document_id),
                                target_provenance=res.target_provenance,
                                verification_type=VerificationType.PDF_TO_PDF.value,
                                status=res.status.value,
                                needs_manual_review=res.needs_manual_review,
                                discrepancies=res.discrepancies,
                            )
                        )

            if include_pdf_to_spreadsheet and (pdf_records or sheet_records):
                for res in verifier.verify_pdf_to_spreadsheets(pdf_records, sheet_records):
                    source_doc = doc_by_id.get(res.source_document_id)
                    orm_items.append(
                        ReconciliationRecord(
                            run_id=run_id,
                            owner_id=(
                                source_doc.owner_id
                                if source_doc is not None
                                else eff_scope.actor_user_id
                            ),
                            tenant_id=tenant_id,
                            source_document_id=uuid.UUID(res.source_document_id),
                            target_document_id=(
                                uuid.UUID(res.target_document_id)
                                if res.target_document_id
                                else None
                            ),
                            target_provenance=res.target_provenance,
                            verification_type=VerificationType.PDF_TO_SPREADSHEET.value,
                            status=res.status.value,
                            needs_manual_review=res.needs_manual_review,
                            discrepancies=res.discrepancies,
                        )
                    )

        persisted = await self._recon_repo.create_many(orm_items)
        for doc in docs:
            await self._audit_repo.append(
                document_id=doc.id,
                owner_id=doc.owner_id,
                tenant_id=doc.tenant_id,
                stage="reconciliation",
                action="reconciliation_executed",
                actor=actor,
                details={"run_id": str(run_id)},
            )
        await self._session.commit()

        serialized = [ReconciliationItemResponse.model_validate(item) for item in persisted]
        matched = sum(1 for item in serialized if item.status == "matched")
        return ReconciliationRunResponse(
            run_id=run_id,
            total_checked=len(serialized),
            matched_count=matched,
            discrepancy_count=len(serialized) - matched,
            items=serialized,
        )

    async def review_discrepancy(
        self,
        *,
        record_id: uuid.UUID,
        request: ReconciliationReviewRequest,
        actor: str,
        scope: AccessScope | None = None,
    ) -> ReconciliationItemResponse:
        """Mark a scoped reconciliation record as reviewed or resolved."""
        updated = await self._recon_repo.update_review(
            record_id,
            needs_manual_review=request.needs_manual_review,
            reviewed_by=actor,
            resolution_note=request.resolution_note,
            scope=scope,
        )
        await self._session.commit()
        return ReconciliationItemResponse.model_validate(updated)


def _parse_sheet_location(source_location: str | None) -> tuple[str, int]:
    """Parse '{sheet}!row:{n}' provenance into (sheet_name, row_number)."""
    if not source_location or "!row:" not in source_location:
        return ("sheet", 1)
    sheet_name, row_str = source_location.split("!row:", 1)
    try:
        return (sheet_name, int(row_str))
    except ValueError:
        return (sheet_name, 1)
