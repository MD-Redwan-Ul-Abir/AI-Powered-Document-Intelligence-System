"""End-to-end API contract, database persistence, integrity, and cache invalidation tests."""

from __future__ import annotations

import io
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

import openpyxl  # type: ignore[import-untyped]
from PIL import Image, ImageDraw
from sqlalchemy import func, select

from app.core.redis import cache_get_json
from app.db.models import (
    AuditLog,
    Document,
    ExtractionRecord,
    LineItemRecord,
    ProcessingJob,
    ReconciliationRecord,
    ValidationIssueRecord,
)
from app.services.llm_clients import DeterministicHashEmbeddingClient
from app.workers.tasks import execute_document_job_async
from tests.conftest import MockInvoiceLLMClient, make_digital_pdf_bytes

if TYPE_CHECKING:
    import fakeredis.aioredis
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.config import Settings


def _make_png_bytes() -> bytes:
    """Create a small PNG receipt image in memory."""
    img = Image.new("RGB", (500, 140), color=(250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.text((20, 40), "INVOICE INV-PNG-1 TOTAL 100.00 USD", fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_xlsx_bytes() -> bytes:
    """Create a multi-sheet XLSX workbook in memory."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Invoices"
    ws.append(["invoice_number", "invoice_date", "supplier_name", "tax", "total"])
    ws.append(
        ["INV-2026-1001", "2026-11-15", "Acme Cloud Infrastructure Ltd.", "120.00", "1320.00"]
    )
    ws.append(["INV-2026-1002", "2026-11-18", "Delta Office Supplies Co.", "50.00", "550.00"])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


async def test_health_metrics_and_idempotency_key_upload(
    api_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify root /health, /metrics/summary, multi-format upload, and Idempotency-Key."""
    health = await api_client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ready"
    assert health.json()["checks"]["database"]["status"] == "ok"

    pdf_bytes = make_digital_pdf_bytes(
        "INVOICE INV-2026-1001\nDate: 2026-11-15\nSupplier: Acme Cloud Infrastructure Ltd.\n"
        "Subtotal: 1200.00\nTax: 120.00\nTotal: 1320.00"
    )
    png_bytes = _make_png_bytes()
    xlsx_bytes = _make_xlsx_bytes()
    csv_bytes = (
        b"invoice_number;invoice_date;supplier_name;tax;total\n"
        b"INV-2026-1009;2026-11-19;CSV Vendor;10.00;110.00\n"
    )

    headers = {"Idempotency-Key": "upload-batch-001"}
    r1 = await api_client.post(
        "/api/v1/documents/upload",
        headers=headers,
        files=[
            ("files", ("invoice.pdf", pdf_bytes, "application/pdf")),
            ("files", ("receipt.png", png_bytes, "image/png")),
            (
                "files",
                (
                    "ledger.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            ),
            ("files", ("vendor.csv", csv_bytes, "text/csv")),
        ],
    )
    assert r1.status_code == 202
    items1 = r1.json()
    assert len(items1) == 4
    assert [i["detected_format"] for i in items1] == ["pdf", "png", "xlsx", "csv"]

    # Replaying the exact same Idempotency-Key returns identical response without extra DB rows
    r2 = await api_client.post(
        "/api/v1/documents/upload",
        headers=headers,
        files=[("files", ("corrupted_ignored.pdf", b"NOT_A_PDF", "application/pdf"))],
    )
    assert r2.status_code == 202
    assert r2.json() == items1

    async with session_factory() as session:
        doc_count = int((await session.execute(select(func.count(Document.id)))).scalar_one())
        job_count = int((await session.execute(select(func.count(ProcessingJob.id)))).scalar_one())
        assert doc_count == 4
        assert job_count == 4

    metrics = await api_client.get("/api/v1/metrics/summary")
    assert metrics.status_code == 200
    assert metrics.json()["total_documents"] == 4
    assert metrics.json()["total_jobs"] == 4


async def test_full_db_persistence_decimal_precision_filters_cascade_and_cache(
    api_client: AsyncClient,
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    """Verify DB persistence across all 7 tables, filters, Decimal precision, and cascades."""
    pdf_bytes = make_digital_pdf_bytes(
        "INVOICE INV-2026-1002\nDate: 2026-11-18\nSupplier: Delta Office Supplies Co.\n"
        "Subtotal: 500.00\nTax: 50.00\nTotal: 580.00"
    )
    xlsx_bytes = _make_xlsx_bytes()

    up_pdf = (
        await api_client.post(
            "/api/v1/documents/upload",
            files={"files": ("delta.pdf", pdf_bytes, "application/pdf")},
        )
    ).json()[0]
    up_xlsx = (
        await api_client.post(
            "/api/v1/documents/upload",
            files={
                "files": (
                    "ledger.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    ).json()[0]

    for item in (up_pdf, up_xlsx):
        await execute_document_job_async(
            document_id=uuid.UUID(item["document_id"]),
            job_id=uuid.UUID(item["job_id"]),
            session_factory=session_factory,
            redis=fake_redis,
            settings=test_settings,
            llm_client=MockInvoiceLLMClient(),
            embedding_provider=DeterministicHashEmbeddingClient(768),
        )

    pdf_doc_id = uuid.UUID(up_pdf["document_id"])

    # Verify /api/v1/extractions filters (only PDF fails; XLSX ledger is not a duplicate)
    invalid_exts = await api_client.get(
        "/api/v1/extractions",
        params={"is_valid": "false", "needs_manual_review": "true", "supplier_name": "Delta"},
    )
    assert invalid_exts.status_code == 200
    assert invalid_exts.json()["total"] == 1
    ext_item = invalid_exts.json()["items"][0]
    ext_id = uuid.UUID(ext_item["id"])
    assert Decimal(ext_item["total"]) == Decimal("580.00")

    # Verify /api/v1/jobs listing & document reprocess route
    jobs_resp = await api_client.get(
        "/api/v1/jobs",
        params={"status": "completed", "queue_name": "high_priority"},
    )
    assert jobs_resp.status_code == 200
    assert jobs_resp.json()["total"] == 2

    # Populate detail & search caches in Redis
    assert (await api_client.get(f"/api/v1/documents/{pdf_doc_id}")).status_code == 200
    assert await cache_get_json(fake_redis, f"doc:detail:{pdf_doc_id}:global") is not None
    search_resp = await api_client.get("/api/v1/search", params={"q": "Delta", "mode": "hybrid"})
    assert search_resp.status_code == 200
    assert search_resp.json()["cache_hit"] is False
    search_cached = await api_client.get("/api/v1/search", params={"q": "Delta", "mode": "hybrid"})
    assert search_cached.json()["cache_hit"] is True

    # Apply manual correction with exact 4-decimal Decimal precision + reconcile_after_save=True
    patch_resp = await api_client.patch(
        f"/api/v1/extractions/{ext_id}",
        json={
            "expected_version": 1,
            "subtotal": "500.1234",
            "tax": "50.0000",
            "total": "550.1234",
            "customer_name": "Care Guide",
            "line_items": [
                {
                    "description": "Ergonomic Desk Chair",
                    "quantity": "2.0000",
                    "unit_price": "250.0617",
                    "amount": "500.1234",
                }
            ],
            "resolution_note": "Precision decimal test",
            "reconcile_after_save": True,
        },
    )
    assert patch_resp.status_code == 200
    corrected = patch_resp.json()
    assert Decimal(corrected["total"]) == Decimal("550.1234")
    assert corrected["version"] == 2
    assert corrected["is_valid"] is True

    # Detail cache must be invalidated after PATCH
    assert await cache_get_json(fake_redis, f"doc:detail:{pdf_doc_id}:global") is None

    # Verify /api/v1/extractions/{id}/history returns audit event
    history_resp = await api_client.get(f"/api/v1/extractions/{ext_id}/history")
    assert history_resp.status_code == 200
    assert len(history_resp.json()) >= 1
    assert history_resp.json()[0]["action"] == "extraction_corrected"

    # Verify /api/v1/reconciliation & /resolve
    recon_list = await api_client.get("/api/v1/reconciliation")
    assert recon_list.status_code == 200
    assert recon_list.json()["total"] >= 1
    recon_id = recon_list.json()["items"][0]["id"]
    resolved_resp = await api_client.patch(
        f"/api/v1/reconciliation/{recon_id}/resolve",
        json={"needs_manual_review": False, "resolution_note": "Resolved via /resolve"},
    )
    assert resolved_resp.status_code == 200
    assert resolved_resp.json()["needs_manual_review"] is False

    # Verify all database tables have expected FK integrity and numeric Decimal precision
    async with session_factory() as session:
        ext_db = (
            await session.execute(select(ExtractionRecord).where(ExtractionRecord.id == ext_id))
        ).scalar_one()
        assert ext_db.total == Decimal("550.1234")
        assert ext_db.version == 2

        line_items = list(
            (
                await session.execute(
                    select(LineItemRecord).where(LineItemRecord.extraction_id == ext_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(line_items) == 1
        assert line_items[0].unit_price == Decimal("250.0617")

        audit_count = int((await session.execute(select(func.count(AuditLog.id)))).scalar_one())
        recon_count = int(
            (await session.execute(select(func.count(ReconciliationRecord.id)))).scalar_one()
        )
        assert audit_count >= 3
        assert recon_count >= 1

    # Verify POST /api/v1/documents/{id}/reprocess
    reproc = await api_client.post(f"/api/v1/documents/{pdf_doc_id}/reprocess")
    assert reproc.status_code == 202
    assert reproc.json()["status"] == "queued"

    # Verify DELETE /api/v1/documents/{id} soft-deletes while preserving AuditLog history
    del_resp = await api_client.delete(f"/api/v1/documents/{pdf_doc_id}")
    assert del_resp.status_code == 204
    assert (await api_client.get(f"/api/v1/documents/{pdf_doc_id}")).status_code == 404
    async with session_factory() as session:
        soft_doc = (
            await session.execute(select(Document).where(Document.id == pdf_doc_id))
        ).scalar_one()
        assert soft_doc.deleted_at is not None
        assert (
            await session.execute(
                select(func.count(ExtractionRecord.id)).where(
                    ExtractionRecord.document_id == pdf_doc_id,
                    ExtractionRecord.deleted_at.is_(None),
                )
            )
        ).scalar_one() == 0
        assert (
            await session.execute(
                select(func.count(ValidationIssueRecord.id)).where(
                    ValidationIssueRecord.document_id == pdf_doc_id,
                    ValidationIssueRecord.deleted_at.is_(None),
                )
            )
        ).scalar_one() == 0
        audits = list(
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.document_id == pdf_doc_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) >= 3
        assert any(entry.action == "document_deleted" for entry in audits)
