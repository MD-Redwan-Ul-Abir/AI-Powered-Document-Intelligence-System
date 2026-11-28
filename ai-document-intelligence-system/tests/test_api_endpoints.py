"""Async API endpoint tests for upload, status, corrections, reconciliation, auth, and health."""

from __future__ import annotations

import time
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

import fakeredis.aioredis
import jwt
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import get_dispatcher
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client
from app.db.models import UserRole
from app.main import create_app
from app.services.auth_service import AuthService
from app.services.llm_clients import DeterministicHashEmbeddingClient
from app.workers.tasks import execute_document_job_async
from tests.conftest import FakeJobDispatcher, MockInvoiceLLMClient, make_digital_pdf_bytes

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def test_health_live_and_ready_probes(api_client: AsyncClient) -> None:
    """Verify liveness, readiness, and X-Correlation-ID propagation."""
    live = await api_client.get("/api/v1/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"
    assert "X-Correlation-ID" in live.headers

    ready = await api_client.get("/api/v1/health/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["redis"]["status"] == "ok"


async def test_upload_corrupted_file_rejected_cleanly(
    api_client: AsyncClient,
    test_settings: Settings,
) -> None:
    """Verify uploading a corrupted PDF returns 400 and leaves no leaked files."""
    resp = await api_client.post(
        "/api/v1/documents/upload",
        files={"files": ("bad.pdf", b"PLAIN_TEXT_FAKE_PDF", "application/pdf")},
    )
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "CORRUPTED_FILE"
    stored_files = [p for p in test_settings.storage_local_path.rglob("*") if p.is_file()]
    assert stored_files == []


async def test_full_document_lifecycle_correction_optimistic_lock_and_delete(
    api_client: AsyncClient,
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    fake_redis: fakeredis.aioredis.FakeRedis,
    fake_dispatcher: FakeJobDispatcher,
) -> None:
    """Test upload -> worker -> cache -> manual correction -> 409 conflict -> audit -> delete."""
    pdf_bytes = make_digital_pdf_bytes(
        "INVOICE\nInvoice Number: INV-2026-1002\nDate: 2026-11-18\n"
        "Supplier: Delta Office Supplies Co.\nSubtotal: 500.00\nTax: 50.00\nTotal: 580.00"
    )
    upload_resp = await api_client.post(
        "/api/v1/documents/upload",
        files={"files": ("../unsafe/invoice.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 202
    uploaded = upload_resp.json()[0]
    doc_id = uuid.UUID(uploaded["document_id"])
    job_id = uuid.UUID(uploaded["job_id"])
    assert uploaded["filename"] == "invoice.pdf"
    assert uploaded["queue_name"] == "high_priority"
    assert uploaded["deduplicated"] is False
    assert len(fake_dispatcher.dispatched) == 1

    # Run background worker pipeline
    final_status = await execute_document_job_async(
        document_id=doc_id,
        job_id=job_id,
        session_factory=session_factory,
        redis=fake_redis,
        settings=test_settings,
        llm_client=MockInvoiceLLMClient(),
        embedding_provider=DeterministicHashEmbeddingClient(768),
    )
    assert final_status == "needs_review"

    # Verify job status & document detail
    job_resp = await api_client.get(f"/api/v1/jobs/{job_id}")
    assert job_resp.status_code == 200
    assert job_resp.json()["progress_percent"] == 100
    assert job_resp.json()["status"] == "completed"

    detail_resp = await api_client.get(f"/api/v1/documents/{doc_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["status"] == "needs_review"
    assert len(detail["extractions"]) == 1
    extraction = detail["extractions"][0]
    ext_id = extraction["id"]
    assert extraction["is_valid"] is False
    assert extraction["version"] == 1

    # Second read uses Redis cache
    cached_detail = await api_client.get(f"/api/v1/documents/{doc_id}")
    assert cached_detail.status_code == 200

    # Apply manual correction fixing total 580.00 -> 550.00
    patch_resp = await api_client.patch(
        f"/api/v1/extractions/{ext_id}",
        json={
            "expected_version": 1,
            "total": "550.00",
            "customer_name": "Care Guide",
            "resolution_note": "Verified against bank receipt",
            "reconcile_after_save": False,
        },
    )
    assert patch_resp.status_code == 200
    corrected = patch_resp.json()
    assert Decimal(corrected["total"]) == Decimal("550.00")
    assert corrected["is_valid"] is True
    assert corrected["needs_manual_review"] is False
    assert corrected["is_manually_corrected"] is True
    assert corrected["version"] == 2

    # Stale expected_version must raise 409 Conflict
    stale_resp = await api_client.patch(
        f"/api/v1/extractions/{ext_id}",
        json={"expected_version": 1, "total": "999.00", "reconcile_after_save": False},
    )
    assert stale_resp.status_code == 409
    assert stale_resp.json()["error_code"] == "VERSION_CONFLICT"

    # Verify audit trail includes upload, processing, and manual correction
    audit_resp = await api_client.get(f"/api/v1/documents/{doc_id}/audit-logs")
    assert audit_resp.status_code == 200
    actions = {entry["action"] for entry in audit_resp.json()}
    assert {"document_uploaded", "processing_completed", "extraction_corrected"} <= actions

    # Verify reprocessing creates a fresh queued job
    reprocess_resp = await api_client.post(f"/api/v1/jobs/{job_id}/reprocess")
    assert reprocess_resp.status_code == 202
    assert reprocess_resp.json()["status"] == "queued"
    assert len(fake_dispatcher.dispatched) == 2

    # Verify delete removes document & stored file
    del_resp = await api_client.delete(f"/api/v1/documents/{doc_id}")
    assert del_resp.status_code == 204
    missing_resp = await api_client.get(f"/api/v1/documents/{doc_id}")
    assert missing_resp.status_code == 404


async def test_reconciliation_run_and_discrepancy_review(
    api_client: AsyncClient,
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    """Verify PDF-to-Spreadsheet cross-verification via API detects and reviews mismatch."""
    pdf_bytes = make_digital_pdf_bytes(
        "INVOICE INV-2026-1002\nDate: 2026-11-18\n"
        "Supplier: Delta Office Supplies Co.\nTotal: 580.00"
    )
    csv_bytes = (
        b"invoice_number;invoice_date;supplier_name;tax;total\n"
        b"INV-2026-1002;2026-11-18;Delta Office Supplies Co.;50.00;550.00\n"
    )

    r1 = await api_client.post(
        "/api/v1/documents/upload",
        files={"files": ("delta.pdf", pdf_bytes, "application/pdf")},
    )
    r2 = await api_client.post(
        "/api/v1/documents/upload",
        files={"files": ("ledger.csv", csv_bytes, "text/csv")},
    )
    pdf_up = r1.json()[0]
    csv_up = r2.json()[0]

    for item in (pdf_up, csv_up):
        await execute_document_job_async(
            document_id=uuid.UUID(item["document_id"]),
            job_id=uuid.UUID(item["job_id"]),
            session_factory=session_factory,
            redis=fake_redis,
            settings=test_settings,
            llm_client=MockInvoiceLLMClient(),
            embedding_provider=DeterministicHashEmbeddingClient(768),
        )

    recon_resp = await api_client.post(
        "/api/v1/reconciliation/run",
        json={"include_pdf_to_pdf": False, "include_pdf_to_spreadsheet": True},
    )
    assert recon_resp.status_code == 200
    run_body = recon_resp.json()
    assert run_body["discrepancy_count"] == 1
    mismatch = run_body["items"][0]
    assert mismatch["status"] == "amount_mismatch"
    assert mismatch["needs_manual_review"] is True

    review_resp = await api_client.patch(
        f"/api/v1/reconciliation/{mismatch['id']}/review",
        json={"needs_manual_review": False, "resolution_note": "Approved variance"},
    )
    assert review_resp.status_code == 200
    assert review_resp.json()["needs_manual_review"] is False
    assert review_resp.json()["resolution_note"] == "Approved variance"


async def test_auth_guard_enforces_api_key_and_jwt(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify API key and JWT Bearer guards when auth_enabled=True."""
    secured_settings = test_settings.model_copy(
        update={
            "auth_enabled": True,
            "api_key": "super-secret-api-key",
            "jwt_secret_key": "super-secret-jwt-key-32bytes-min!",
        }
    )
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=secured_settings,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: secured_settings
    app.dependency_overrides[get_dispatcher] = lambda: FakeJobDispatcher()

    try:
        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                unauth = await client.get("/api/v1/documents")
                assert unauth.status_code == 401

                bad_key = await client.get(
                    "/api/v1/documents",
                    headers={"X-API-Key": "wrong-key"},
                )
                assert bad_key.status_code == 401

                good_key = await client.get(
                    "/api/v1/documents",
                    headers={"X-API-Key": "super-secret-api-key"},
                )
                assert good_key.status_code == 200

                async with session_factory() as session:
                    auth_service = AuthService(
                        session=session,
                        settings=secured_settings,
                        redis=redis_client,
                    )
                    await auth_service.create_user(
                        email="analyst@example.com",
                        password="StrongPassword!123",
                        role=UserRole.REVIEWER,
                    )

                login_resp = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "analyst@example.com", "password": "StrongPassword!123"},
                )
                assert login_resp.status_code == 200
                token = login_resp.json()["access_token"]

                good_jwt = await client.get(
                    "/api/v1/documents",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert good_jwt.status_code == 200

                # JWT without exp, sub, or jti, or expired / unknown-user JWT must be rejected
                no_exp_token = jwt.encode(
                    {"sub": str(uuid.uuid4()), "jti": "jti-1"},
                    secured_settings.jwt_secret_key,
                    algorithm=secured_settings.jwt_algorithm,
                )
                assert (
                    await client.get(
                        "/api/v1/documents",
                        headers={"Authorization": f"Bearer {no_exp_token}"},
                    )
                ).status_code == 401

                no_sub_token = jwt.encode(
                    {"exp": int(time.time()) + 300, "jti": "jti-2"},
                    secured_settings.jwt_secret_key,
                    algorithm=secured_settings.jwt_algorithm,
                )
                assert (
                    await client.get(
                        "/api/v1/documents",
                        headers={"Authorization": f"Bearer {no_sub_token}"},
                    )
                ).status_code == 401

                no_jti_token = jwt.encode(
                    {"sub": str(uuid.uuid4()), "exp": int(time.time()) + 300},
                    secured_settings.jwt_secret_key,
                    algorithm=secured_settings.jwt_algorithm,
                )
                assert (
                    await client.get(
                        "/api/v1/documents",
                        headers={"Authorization": f"Bearer {no_jti_token}"},
                    )
                ).status_code == 401

                expired_token = jwt.encode(
                    {"sub": str(uuid.uuid4()), "jti": "jti-3", "exp": int(time.time()) - 60},
                    secured_settings.jwt_secret_key,
                    algorithm=secured_settings.jwt_algorithm,
                )
                assert (
                    await client.get(
                        "/api/v1/documents",
                        headers={"Authorization": f"Bearer {expired_token}"},
                    )
                ).status_code == 401

                unknown_user_token = jwt.encode(
                    {"sub": str(uuid.uuid4()), "jti": "jti-4", "exp": int(time.time()) + 300},
                    secured_settings.jwt_secret_key,
                    algorithm=secured_settings.jwt_algorithm,
                )
                assert (
                    await client.get(
                        "/api/v1/documents",
                        headers={"Authorization": f"Bearer {unknown_user_token}"},
                    )
                ).status_code == 401

                # Liveness & basic readiness stay open; metrics & include_workers require auth
                assert (await client.get("/api/v1/health/live")).status_code == 200
                assert (await client.get("/api/v1/health")).status_code == 200
                assert (
                    await client.get("/api/v1/health?include_workers=true")
                ).status_code == 401
                assert (
                    await client.get(
                        "/api/v1/health?include_workers=true",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                ).status_code == 200
                assert (await client.get("/api/v1/metrics/summary")).status_code == 401
                assert (
                    await client.get(
                        "/api/v1/metrics/summary",
                        headers={"X-API-Key": "super-secret-api-key"},
                    )
                ).status_code == 200
    finally:
        await close_redis_client(redis_client)
