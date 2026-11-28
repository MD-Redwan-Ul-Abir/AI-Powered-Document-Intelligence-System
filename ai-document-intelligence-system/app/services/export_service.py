"""Scoped CSV, JSON, and Markdown export generation with formula-injection protection."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from app.core.security import AccessScope, build_unrestricted_scope
from app.repositories.audit_repo import AuditLogRepository
from app.repositories.document_repo import DocumentRepository
from app.repositories.exceptions import RecordNotFoundError
from app.repositories.extraction_repo import ExtractionRepository
from app.repositories.reconciliation_repo import (
    ReconciliationRepository,
    ReconciliationRunRepository,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class DataExportFormat(StrEnum):
    """Supported download formats for structured tabular exports."""

    CSV = "csv"
    JSON = "json"


class AuditExportFormat(StrEnum):
    """Supported download formats for document audit trail reports."""

    CSV = "csv"
    JSON = "json"
    MARKDOWN = "markdown"


@dataclass(frozen=True, slots=True)
class ExportArtifact:
    """Serialized downloadable export payload paired with MIME type and filename."""

    content: bytes
    media_type: str
    filename: str


def sanitize_csv_cell(value: Any) -> str:
    """Format cell text and neutralize spreadsheet formula-injection prefixes."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        text = json.dumps(value, ensure_ascii=False, default=str)
    else:
        text = str(value)
    stripped = text.lstrip(" ")
    if text.startswith(_CSV_FORMULA_PREFIXES) or stripped.startswith(_CSV_FORMULA_PREFIXES):
        return f"'{text}"
    return text


def serialize_csv_bytes(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> bytes:
    """Serialize sanitized CSV rows into UTF-8 bytes with Unix line endings."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([sanitize_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    return buffer.getvalue().encode("utf-8")


def _escape_markdown_cell(value: Any) -> str:
    """Escape pipe characters and line breaks inside Markdown table cells."""
    if value is None:
        return "-"
    text = (
        json.dumps(value, ensure_ascii=False, default=str)
        if isinstance(value, (list, dict))
        else str(value)
    )
    return text.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


class ExportService:
    """Builds scoped CSV, JSON, and Markdown exports for extractions, recon, and audits."""

    def __init__(self, *, session: AsyncSession) -> None:
        """Inject DB session and initialize scoped repositories."""
        self._doc_repo = DocumentRepository(session)
        self._ext_repo = ExtractionRepository(session)
        self._recon_repo = ReconciliationRepository(session)
        self._run_repo = ReconciliationRunRepository(session)
        self._audit_repo = AuditLogRepository(session)

    async def export_extractions(
        self,
        *,
        export_format: DataExportFormat,
        is_valid: bool | None = None,
        needs_manual_review: bool | None = None,
        supplier_name: str | None = None,
        invoice_number: str | None = None,
        document_id: UUID | None = None,
        scope: AccessScope | None = None,
    ) -> ExportArtifact:
        """Export scoped financial extraction records in CSV or JSON format."""
        eff_scope = scope or build_unrestricted_scope()
        if document_id is not None:
            await self._doc_repo.verify_ids_in_scope([document_id], scope=eff_scope)

        records = await self._ext_repo.list_for_export(
            is_valid=is_valid,
            needs_manual_review=needs_manual_review,
            supplier_name=supplier_name,
            invoice_number=invoice_number,
            document_id=document_id,
            scope=eff_scope,
        )

        payload_rows: list[dict[str, Any]] = [
            {
                "extraction_id": str(rec.id),
                "document_id": str(rec.document_id),
                "record_index": rec.record_index,
                "source_location": rec.source_location,
                "invoice_number": rec.invoice_number,
                "invoice_date": rec.invoice_date,
                "supplier_name": rec.supplier_name,
                "customer_name": rec.customer_name,
                "currency": rec.currency,
                "subtotal": str(rec.subtotal) if rec.subtotal is not None else None,
                "tax": str(rec.tax) if rec.tax is not None else None,
                "total": str(rec.total) if rec.total is not None else None,
                "is_valid": rec.is_valid,
                "needs_manual_review": rec.needs_manual_review,
                "is_manually_corrected": rec.is_manually_corrected,
                "version": rec.version,
                "uncertain_fields": list(rec.uncertain_fields),
                "line_item_count": len(rec.line_items),
                "validation_issue_codes": [issue.rule_code for issue in rec.validation_issues],
                "updated_at": rec.updated_at.isoformat(),
            }
            for rec in records
        ]

        if export_format == DataExportFormat.JSON:
            body = json.dumps(
                {
                    "export_type": "extractions",
                    "generated_at": datetime.now(UTC).isoformat(),
                    "total_records": len(payload_rows),
                    "items": payload_rows,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            return ExportArtifact(
                content=body,
                media_type="application/json; charset=utf-8",
                filename="extractions_export.json",
            )

        headers = (
            "extraction_id",
            "document_id",
            "record_index",
            "source_location",
            "invoice_number",
            "invoice_date",
            "supplier_name",
            "customer_name",
            "currency",
            "subtotal",
            "tax",
            "total",
            "is_valid",
            "needs_manual_review",
            "is_manually_corrected",
            "version",
            "uncertain_fields",
            "line_item_count",
            "validation_issue_codes",
            "updated_at",
        )
        csv_rows = [[row[col] for col in headers] for row in payload_rows]
        return ExportArtifact(
            content=serialize_csv_bytes(headers, csv_rows),
            media_type="text/csv; charset=utf-8",
            filename="extractions_export.csv",
        )

    async def export_reconciliations(
        self,
        *,
        export_format: DataExportFormat,
        run_id: UUID | None = None,
        status: str | None = None,
        needs_manual_review: bool | None = None,
        scope: AccessScope | None = None,
    ) -> ExportArtifact:
        """Export scoped cross-verification records in CSV or JSON format."""
        eff_scope = scope or build_unrestricted_scope()
        records = await self._recon_repo.list_for_export(
            run_id=run_id,
            status=status,
            needs_manual_review=needs_manual_review,
            scope=eff_scope,
        )
        if run_id is not None and not records:
            run = await self._run_repo.get_by_id(run_id, scope=eff_scope)
            if run is None:
                raise RecordNotFoundError(f"ReconciliationRun {run_id} not found.")

        payload_rows: list[dict[str, Any]] = [
            {
                "record_id": str(rec.id),
                "run_id": str(rec.run_id),
                "verification_type": rec.verification_type,
                "status": rec.status,
                "needs_manual_review": rec.needs_manual_review,
                "source_document_id": str(rec.source_document_id),
                "target_document_id": (
                    str(rec.target_document_id) if rec.target_document_id is not None else None
                ),
                "target_provenance": rec.target_provenance,
                "discrepancies": list(rec.discrepancies),
                "reviewed_by": rec.reviewed_by,
                "resolution_note": rec.resolution_note,
                "created_at": rec.created_at.isoformat(),
                "updated_at": rec.updated_at.isoformat(),
            }
            for rec in records
        ]

        suffix = f"_{run_id}" if run_id is not None else ""
        if export_format == DataExportFormat.JSON:
            body = json.dumps(
                {
                    "export_type": "reconciliation",
                    "run_id": str(run_id) if run_id is not None else None,
                    "generated_at": datetime.now(UTC).isoformat(),
                    "total_records": len(payload_rows),
                    "items": payload_rows,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            return ExportArtifact(
                content=body,
                media_type="application/json; charset=utf-8",
                filename=f"reconciliation{suffix}_export.json",
            )

        headers = (
            "record_id",
            "run_id",
            "verification_type",
            "status",
            "needs_manual_review",
            "source_document_id",
            "target_document_id",
            "target_provenance",
            "discrepancies",
            "reviewed_by",
            "resolution_note",
            "created_at",
            "updated_at",
        )
        csv_rows = [[row[col] for col in headers] for row in payload_rows]
        return ExportArtifact(
            content=serialize_csv_bytes(headers, csv_rows),
            media_type="text/csv; charset=utf-8",
            filename=f"reconciliation{suffix}_export.csv",
        )

    async def export_document_audit_report(
        self,
        *,
        document_id: UUID,
        export_format: AuditExportFormat,
        scope: AccessScope | None = None,
    ) -> ExportArtifact:
        """Export a scoped document's immutable audit report in JSON, CSV, or Markdown format."""
        eff_scope = scope or build_unrestricted_scope()
        doc = await self._doc_repo.get_by_id(
            document_id,
            scope=eff_scope,
            include_deleted=True,
        )
        if doc is None:
            raise RecordNotFoundError(f"Document {document_id} not found.")

        logs = await self._audit_repo.list_by_document(document_id, scope=eff_scope)
        extractions = await self._ext_repo.list_by_document(document_id, scope=eff_scope)
        all_recons = await self._recon_repo.list_for_export(scope=eff_scope)
        doc_recons = [
            rec
            for rec in all_recons
            if rec.source_document_id == document_id or rec.target_document_id == document_id
        ]

        generated_at = datetime.now(UTC).isoformat()
        doc_meta: dict[str, Any] = {
            "id": str(doc.id),
            "filename": doc.filename,
            "original_filename": doc.original_filename,
            "detected_format": doc.detected_format,
            "status": doc.status,
            "sha256_hash": doc.sha256_hash,
            "page_count": doc.page_count,
            "ocr_confidence": doc.ocr_confidence,
            "version": doc.version,
            "deleted_at": doc.deleted_at.isoformat() if doc.deleted_at is not None else None,
            "created_at": doc.created_at.isoformat(),
        }
        ext_summaries = [
            {
                "id": str(ext.id),
                "invoice_number": ext.invoice_number,
                "invoice_date": ext.invoice_date,
                "supplier_name": ext.supplier_name,
                "currency": ext.currency,
                "total": str(ext.total) if ext.total is not None else None,
                "is_valid": ext.is_valid,
                "needs_manual_review": ext.needs_manual_review,
                "version": ext.version,
            }
            for ext in extractions
        ]
        recon_summaries = [
            {
                "id": str(rec.id),
                "run_id": str(rec.run_id),
                "verification_type": rec.verification_type,
                "status": rec.status,
                "needs_manual_review": rec.needs_manual_review,
                "reviewed_by": rec.reviewed_by,
                "resolution_note": rec.resolution_note,
            }
            for rec in doc_recons
        ]
        audit_entries = [
            {
                "audit_id": str(entry.id),
                "document_id": str(entry.document_id),
                "extraction_id": str(entry.extraction_id) if entry.extraction_id else None,
                "stage": entry.stage,
                "action": entry.action,
                "actor": entry.actor,
                "details": entry.details,
                "created_at": entry.created_at.isoformat(),
            }
            for entry in logs
        ]

        if export_format == AuditExportFormat.JSON:
            report_payload = {
                "report_type": "document_audit_report",
                "generated_at": generated_at,
                "document": doc_meta,
                "summary": {
                    "extraction_count": len(ext_summaries),
                    "pending_review_extractions": sum(
                        1 for e in extractions if e.needs_manual_review
                    ),
                    "reconciliation_count": len(recon_summaries),
                    "unresolved_reconciliations": sum(
                        1 for r in doc_recons if r.needs_manual_review
                    ),
                    "audit_event_count": len(audit_entries),
                },
                "extractions": ext_summaries,
                "reconciliations": recon_summaries,
                "audit_logs": audit_entries,
            }
            return ExportArtifact(
                content=json.dumps(report_payload, ensure_ascii=False, indent=2).encode("utf-8"),
                media_type="application/json; charset=utf-8",
                filename=f"document_{document_id}_audit_report.json",
            )

        if export_format == AuditExportFormat.CSV:
            headers = (
                "audit_id",
                "document_id",
                "document_filename",
                "extraction_id",
                "stage",
                "action",
                "actor",
                "details",
                "created_at",
            )
            csv_rows = [
                [
                    entry["audit_id"],
                    entry["document_id"],
                    doc.filename,
                    entry["extraction_id"],
                    entry["stage"],
                    entry["action"],
                    entry["actor"],
                    entry["details"],
                    entry["created_at"],
                ]
                for entry in audit_entries
            ]
            return ExportArtifact(
                content=serialize_csv_bytes(headers, csv_rows),
                media_type="text/csv; charset=utf-8",
                filename=f"document_{document_id}_audit_logs.csv",
            )

        lines: list[str] = [
            f"# Document Audit Report — {_escape_markdown_cell(doc.filename)}",
            "",
            f"- **Generated At:** `{generated_at}`",
            f"- **Document ID:** `{doc.id}`",
            f"- **Detected Format:** `{doc.detected_format}`",
            f"- **Status:** `{doc.status}`",
            f"- **SHA-256:** `{doc.sha256_hash}`",
            f"- **Extractions:** {len(ext_summaries)} "
            f"(Pending Review: {sum(1 for e in extractions if e.needs_manual_review)})",
            f"- **Reconciliations:** {len(recon_summaries)} "
            f"(Unresolved: {sum(1 for r in doc_recons if r.needs_manual_review)})",
            f"- **Audit Events:** {len(audit_entries)}",
            "",
            "## Extraction Summary",
            "",
            "| Extraction ID | Invoice # | Supplier | Total | Valid | Needs Review | Version |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        if ext_summaries:
            for ext in ext_summaries:
                lines.append(
                    f"| `{ext['id']}` | {_escape_markdown_cell(ext['invoice_number'])} | "
                    f"{_escape_markdown_cell(ext['supplier_name'])} | "
                    f"{_escape_markdown_cell(ext['total'])} | "
                    f"{ext['is_valid']} | {ext['needs_manual_review']} | {ext['version']} |"
                )
        else:
            lines.append("| _No active extractions_ | - | - | - | - | - | - |")

        lines.extend(
            [
                "",
                "## Audit Timeline",
                "",
                "| Timestamp (UTC) | Stage | Action | Actor | Extraction ID | Details |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        if audit_entries:
            for entry in audit_entries:
                lines.append(
                    f"| `{entry['created_at']}` | {_escape_markdown_cell(entry['stage'])} | "
                    f"{_escape_markdown_cell(entry['action'])} | "
                    f"{_escape_markdown_cell(entry['actor'])} | "
                    f"{_escape_markdown_cell(entry['extraction_id'])} | "
                    f"`{_escape_markdown_cell(entry['details'])}` |"
                )
        else:
            lines.append("| _No audit events_ | - | - | - | - | - |")

        return ExportArtifact(
            content="\n".join(lines).encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            filename=f"document_{document_id}_audit_report.md",
        )
