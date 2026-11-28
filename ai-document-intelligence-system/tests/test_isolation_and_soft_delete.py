"""Phase 3 tests: tenant/owner/hierarchy isolation, scoped dedup/cache, soft delete, audit."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import fakeredis.aioredis
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, func, inspect, select

from alembic import command
from app.api.dependencies import get_dispatcher, get_embedding_provider
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client
from app.db.models import (
    AuditLog,
    Document,
    ExtractionRecord,
    ProcessingJob,
    ReconciliationRecord,
    UserRole,
    ValidationIssueRecord,
)
from app.main import create_app
from app.services.auth_service import AuthService
from app.services.llm_clients import DeterministicHashEmbeddingClient
from app.workers.tasks import execute_document_job_async
from tests.conftest import FakeJobDispatcher, MockInvoiceLLMClient, make_digital_pdf_bytes

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_secured_settings(base: Settings) -> Settings:
    """Create auth-enabled Settings for isolation and soft-delete tests."""
    return base.model_copy(
        update={
            "auth_enabled": True,
            "api_key": "phase3-service-api-key-secret!",
            "jwt_secret_key": "phase3-jwt-signing-secret-32-bytes-minimum!",
            "jwt_algorithm": "HS256",
            "rate_limit_enabled": False,
        }
    )


async def _login(client: AsyncClient, email: str, password: str) -> dict[str, str]:
    """Authenticate user via /auth/login and return Authorization header dict."""
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_alembic_0003_schema_migration_and_audit_restrict_fk(tmp_path: Path) -> None:
    """Verify Alembic 0003 adds tenant/owner/deleted_at columns and RESTRICT audit FK."""
    db_path = tmp_path / "phase3_mig.db"
    cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")

    command.upgrade(cfg, "head")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        insp = inspect(engine)
        for table in (
            "documents",
            "processing_jobs",
            "extraction_records",
            "reconciliation_records",
        ):
            cols = {c["name"] for c in insp.get_columns(table)}
            assert {"owner_id", "tenant_id", "deleted_at"} <= cols

        audit_cols = {c["name"] for c in insp.get_columns("audit_logs")}
        assert {"owner_id", "tenant_id"} <= audit_cols
        assert "deleted_at" not in audit_cols
        doc_fks = [
            fk
            for fk in insp.get_foreign_keys("audit_logs")
            if fk.get("referred_table") == "documents"
        ]
        assert len(doc_fks) == 1
        assert doc_fks[0]["options"].get("ondelete") == "RESTRICT"

        command.downgrade(cfg, "0002_user_sessions_and_rbac")
        down_doc_cols = {c["name"] for c in inspect(engine).get_columns("documents")}
        assert "owner_id" not in down_doc_cols
        assert "deleted_at" not in down_doc_cols

        command.upgrade(cfg, "head")
    finally:
        engine.dispose()


async def test_multi_tenant_hierarchy_idor_dedup_cache_and_reconcile_isolation(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify strict tenant, peer-owner, hierarchy, cache, dedup, and reconciliation scoping."""
    cfg = _make_secured_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = lambda: FakeJobDispatcher()
    app.dependency_overrides[get_embedding_provider] = lambda: DeterministicHashEmbeddingClient(768)

    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()

    async with session_factory() as session:
        auth = AuthService(session=session, settings=cfg, redis=redis_client)
        await auth.create_user(
            email="platform_admin@example.com",
            password="Password!123",
            role=UserRole.ADMIN,
            tenant_id=None,
        )
        await auth.create_user(
            email="admin_a@example.com",
            password="Password!123",
            role=UserRole.ADMIN,
            tenant_id=tenant_a,
        )
        await auth.create_user(
            email="admin_b@example.com",
            password="Password!123",
            role=UserRole.ADMIN,
            tenant_id=tenant_b,
        )
        rev_b1 = await auth.create_user(
            email="rev_b1@example.com",
            password="Password!123",
            role=UserRole.REVIEWER,
            tenant_id=tenant_b,
        )
        await auth.create_user(
            email="op_b1@example.com",
            password="Password!123",
            role=UserRole.OPERATOR,
            tenant_id=tenant_b,
            manager_id=rev_b1.id,
        )
        await auth.create_user(
            email="op_b2@example.com",
            password="Password!123",
            role=UserRole.OPERATOR,
            tenant_id=tenant_b,
        )

    shared_pdf = make_digital_pdf_bytes(
        "INVOICE\nInvoice Number: INV-2026-1002\nDate: 2026-11-18\n"
        "Supplier: Delta Office Supplies Co.\nSubtotal: 500.00\nTax: 50.00\nTotal: 580.00"
    )
    shared_csv = (
        b"invoice_number;invoice_date;supplier_name;tax;total\n"
        b"INV-2026-1002;2026-11-18;Delta Office Supplies Co.;50.00;550.00\n"
    )

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            hdr_a = await _login(client, "admin_a@example.com", "Password!123")
            hdr_b_admin = await _login(client, "admin_b@example.com", "Password!123")
            hdr_rev_b1 = await _login(client, "rev_b1@example.com", "Password!123")
            hdr_op_b1 = await _login(client, "op_b1@example.com", "Password!123")
            hdr_op_b2 = await _login(client, "op_b2@example.com", "Password!123")
            hdr_platform = await _login(client, "platform_admin@example.com", "Password!123")

            # Identical PDF + identical Idempotency-Key across tenants must NOT collide or dedup
            idem_hdr_a = {**hdr_a, "Idempotency-Key": "shared-idem-key"}
            idem_hdr_b1 = {**hdr_op_b1, "Idempotency-Key": "shared-idem-key"}

            up_a = (
                await client.post(
                    "/api/v1/documents/upload",
                    headers=idem_hdr_a,
                    files={"files": ("delta_a.pdf", shared_pdf, "application/pdf")},
                )
            ).json()[0]
            up_b1 = (
                await client.post(
                    "/api/v1/documents/upload",
                    headers=idem_hdr_b1,
                    files={"files": ("delta_b1.pdf", shared_pdf, "application/pdf")},
                )
            ).json()[0]
            up_b2 = (
                await client.post(
                    "/api/v1/documents/upload",
                    headers=hdr_op_b2,
                    files={"files": ("delta_b2.pdf", shared_pdf, "application/pdf")},
                )
            ).json()[0]
            up_a_csv = (
                await client.post(
                    "/api/v1/documents/upload",
                    headers=hdr_a,
                    files={"files": ("ledger_a.csv", shared_csv, "text/csv")},
                )
            ).json()[0]

            assert up_a["deduplicated"] is False
            assert up_b1["deduplicated"] is False
            assert up_b2["deduplicated"] is False
            assert len({up_a["document_id"], up_b1["document_id"], up_b2["document_id"]}) == 3

            # Same user uploading exact same PDF deduplicates cleanly within their own bucket
            dup_b1 = (
                await client.post(
                    "/api/v1/documents/upload",
                    headers=hdr_op_b1,
                    files={"files": ("delta_b1_again.pdf", shared_pdf, "application/pdf")},
                )
            ).json()[0]
            assert dup_b1["deduplicated"] is True
            assert dup_b1["document_id"] == up_b1["document_id"]

            for item in (up_a, up_b1, up_b2, up_a_csv):
                await execute_document_job_async(
                    document_id=uuid.UUID(item["document_id"]),
                    job_id=uuid.UUID(item["job_id"]),
                    session_factory=session_factory,
                    redis=redis_client,
                    settings=cfg,
                    llm_client=MockInvoiceLLMClient(),
                    embedding_provider=DeterministicHashEmbeddingClient(768),
                )

            doc_a_id = up_a["document_id"]
            doc_b1_id = up_b1["document_id"]
            doc_b2_id = up_b2["document_id"]

            # Horizontal & Cross-Tenant Isolation Checks:
            # 1) Tenant A Admin cannot view Tenant B docs, jobs, extractions, search, or metrics
            assert (
                await client.get(f"/api/v1/documents/{doc_b1_id}", headers=hdr_a)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/documents/{doc_b1_id}/status", headers=hdr_a)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/documents/{doc_b1_id}/extractions", headers=hdr_a)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/documents/{doc_b1_id}/audit-logs", headers=hdr_a)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/jobs/{up_b1['job_id']}", headers=hdr_a)
            ).status_code == 404
            assert (
                await client.delete(f"/api/v1/documents/{doc_b1_id}", headers=hdr_a)
            ).status_code == 404
            assert (
                await client.post(
                    "/api/v1/reconciliation/run",
                    headers=hdr_a,
                    json={"document_ids": [doc_b1_id]},
                )
            ).status_code == 404

            # 2) Tenant B peer operator2 only sees doc_b2, NOT peer op_b1's doc_b1
            list_b2 = (await client.get("/api/v1/documents", headers=hdr_op_b2)).json()
            assert [item["id"] for item in list_b2["items"]] == [doc_b2_id]
            assert (
                await client.get(f"/api/v1/documents/{doc_b1_id}", headers=hdr_op_b2)
            ).status_code == 404

            # 3) Manager rev_b1 sees subordinate op_b1's doc_b1, NOT peer op_b2's doc_b2
            list_rev_b1 = (await client.get("/api/v1/documents", headers=hdr_rev_b1)).json()
            assert [item["id"] for item in list_rev_b1["items"]] == [doc_b1_id]
            assert (
                await client.get(f"/api/v1/documents/{doc_b2_id}", headers=hdr_rev_b1)
            ).status_code == 404

            # 4) Tenant B admin sees both op_b1 & op_b2 inside Tenant B, NEVER Tenant A
            list_b_admin = (await client.get("/api/v1/documents", headers=hdr_b_admin)).json()
            assert {item["id"] for item in list_b_admin["items"]} == {doc_b1_id, doc_b2_id}

            # 5) Redis search cache does not leak Tenant A results to Tenant B
            s_a1 = (
                await client.get("/api/v1/search?q=Delta&mode=hybrid", headers=hdr_a)
            ).json()
            assert s_a1["cache_hit"] is False
            assert {hit["document_id"] for hit in s_a1["items"]} == {
                doc_a_id,
                up_a_csv["document_id"],
            }

            s_b1 = (
                await client.get("/api/v1/search?q=Delta&mode=hybrid", headers=hdr_b_admin)
            ).json()
            assert s_b1["cache_hit"] is False
            assert {hit["document_id"] for hit in s_b1["items"]} == {doc_b1_id, doc_b2_id}

            # 6) Duplicate-invoice check stays tenant-scoped; PATCH does not auto-reconcile
            detail_b1 = (
                await client.get(f"/api/v1/documents/{doc_b1_id}", headers=hdr_rev_b1)
            ).json()
            ext_b1 = detail_b1["extractions"][0]
            rule_codes = {iss["rule_code"] for iss in ext_b1["validation_issues"]}
            assert "DUPLICATE_INVOICE" not in rule_codes

            patch_b1 = await client.patch(
                f"/api/v1/extractions/{ext_b1['id']}",
                headers=hdr_rev_b1,
                json={"expected_version": 1, "total": "550.00"},
            )
            assert patch_b1.status_code == 200
            async with session_factory() as session:
                recon_cnt = int(
                    (
                        await session.execute(select(func.count(ReconciliationRecord.id)))
                    ).scalar_one()
                )
                assert recon_cnt == 0

            # 7) Platform admin global reconciliation partitions by tenant_id (never crosses!)
            recon_all = await client.post(
                "/api/v1/reconciliation/run",
                headers=hdr_platform,
                json={"include_pdf_to_pdf": True, "include_pdf_to_spreadsheet": True},
            )
            assert recon_all.status_code == 200
            for item in recon_all.json()["items"]:
                src = item["source_document_id"]
                tgt = item["target_document_id"]
                if tgt is not None:
                    a_set = {doc_a_id, up_a_csv["document_id"]}
                    b_set = {doc_b1_id, doc_b2_id}
                    assert (src in a_set and tgt in a_set) or (src in b_set and tgt in b_set)

            # 8) Tenant A admin cannot review Tenant B reconciliation record
            recon_b_items = (
                await client.get("/api/v1/reconciliation", headers=hdr_b_admin)
            ).json()["items"]
            assert len(recon_b_items) >= 1
            assert (
                await client.patch(
                    f"/api/v1/reconciliation/{recon_b_items[0]['id']}/review",
                    headers=hdr_a,
                    json={"needs_manual_review": False},
                )
            ).status_code == 404

            # 9) Scoped metrics summary reflects only caller's tenant counts
            m_a = (await client.get("/api/v1/metrics/summary", headers=hdr_a)).json()
            m_b = (await client.get("/api/v1/metrics/summary", headers=hdr_b_admin)).json()
            assert m_a["total_documents"] == 2
            assert m_b["total_documents"] == 2
    finally:
        await close_redis_client(redis_client)


async def test_soft_delete_preserves_audit_logs_and_allows_reupload(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify soft deletes filter active queries, keep immutable AuditLogs, and allow re-upload."""
    cfg = _make_secured_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = lambda: FakeJobDispatcher()
    app.dependency_overrides[get_embedding_provider] = lambda: DeterministicHashEmbeddingClient(768)

    tenant_x = uuid.uuid4()
    async with session_factory() as session:
        auth = AuthService(session=session, settings=cfg, redis=redis_client)
        await auth.create_user(
            email="admin_x@example.com",
            password="Password!123",
            role=UserRole.ADMIN,
            tenant_id=tenant_x,
        )

    pdf_bytes = make_digital_pdf_bytes(
        "INVOICE\nInvoice Number: INV-SOFT-1\nDate: 2026-11-20\n"
        "Supplier: Soft Delete Co.\nSubtotal: 100.00\nTax: 10.00\nTotal: 110.00"
    )

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            hdr = await _login(client, "admin_x@example.com", "Password!123")
            up = (
                await client.post(
                    "/api/v1/documents/upload",
                    headers=hdr,
                    files={"files": ("soft.pdf", pdf_bytes, "application/pdf")},
                )
            ).json()[0]
            doc_id = uuid.UUID(up["document_id"])
            job_id = uuid.UUID(up["job_id"])

            await execute_document_job_async(
                document_id=doc_id,
                job_id=job_id,
                session_factory=session_factory,
                redis=redis_client,
                settings=cfg,
                llm_client=MockInvoiceLLMClient(),
                embedding_provider=DeterministicHashEmbeddingClient(768),
            )

            # Soft-delete via REST API
            del_resp = await client.delete(f"/api/v1/documents/{doc_id}", headers=hdr)
            assert del_resp.status_code == 204

            # Active endpoints return 404 / empty
            assert (await client.get(f"/api/v1/documents/{doc_id}", headers=hdr)).status_code == 404
            assert (
                await client.get(f"/api/v1/documents/{doc_id}/status", headers=hdr)
            ).status_code == 404
            assert (await client.get(f"/api/v1/jobs/{job_id}", headers=hdr)).status_code == 404
            assert (await client.get("/api/v1/documents", headers=hdr)).json()["total"] == 0
            assert (await client.get("/api/v1/extractions", headers=hdr)).json()["total"] == 0
            assert (
                await client.get("/api/v1/metrics/summary", headers=hdr)
            ).json()["total_documents"] == 0

            # Preserved immutable AuditLogs remain readable & include document_deleted event
            audits_resp = await client.get(
                f"/api/v1/documents/{doc_id}/audit-logs",
                headers=hdr,
            )
            assert audits_resp.status_code == 200
            actions = [entry["action"] for entry in audits_resp.json()]
            assert "document_deleted" in actions
            assert "processing_completed" in actions
            assert "document_uploaded" in actions

            async with session_factory() as session:
                doc_row = await session.get(Document, doc_id)
                assert doc_row is not None and doc_row.deleted_at is not None
                ext_cnt = int(
                    (
                        await session.execute(
                            select(func.count(ExtractionRecord.id)).where(
                                ExtractionRecord.document_id == doc_id,
                                ExtractionRecord.deleted_at.is_not(None),
                            )
                        )
                    ).scalar_one()
                )
                job_cnt = int(
                    (
                        await session.execute(
                            select(func.count(ProcessingJob.id)).where(
                                ProcessingJob.document_id == doc_id,
                                ProcessingJob.deleted_at.is_not(None),
                            )
                        )
                    ).scalar_one()
                )
                issue_cnt = int(
                    (
                        await session.execute(
                            select(func.count(ValidationIssueRecord.id)).where(
                                ValidationIssueRecord.document_id == doc_id
                            )
                        )
                    ).scalar_one()
                )
                audit_cnt = int(
                    (
                        await session.execute(
                            select(func.count(AuditLog.id)).where(AuditLog.document_id == doc_id)
                        )
                    ).scalar_one()
                )
                assert ext_cnt >= 1
                assert job_cnt == 1
                assert issue_cnt >= 0
                assert audit_cnt >= 3

            # Re-uploading identical content after soft-delete creates a fresh non-dedup document
            reupload = (
                await client.post(
                    "/api/v1/documents/upload",
                    headers=hdr,
                    files={"files": ("soft_reupload.pdf", pdf_bytes, "application/pdf")},
                )
            ).json()[0]
            assert reupload["deduplicated"] is False
            assert reupload["document_id"] != str(doc_id)
    finally:
        await close_redis_client(redis_client)


async def test_platform_admin_reupload_deduplicates_instead_of_conflict(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    """Platform admin (tenant_id=None, allow_all=True) re-uploading deduplicates cleanly."""
    cfg = _make_secured_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = lambda: FakeJobDispatcher()
    app.dependency_overrides[get_embedding_provider] = lambda: DeterministicHashEmbeddingClient(768)

    async with session_factory() as session:
        auth = AuthService(session=session, settings=cfg, redis=redis_client)
        await auth.create_user(
            email="platform_admin@example.com",
            password="Password!123",
            role=UserRole.ADMIN,
            tenant_id=None,
        )

    pdf_bytes = make_digital_pdf_bytes(
        "INVOICE\nInvoice Number: INV-PLAT-1\nDate: 2026-11-28\n"
        "Supplier: Acme Corp\nSubtotal: 50.00\nTax: 5.00\nTotal: 55.00"
    )

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            hdr = await _login(client, "platform_admin@example.com", "Password!123")
            first_resp = await client.post(
                "/api/v1/documents/upload",
                headers=hdr,
                files={"files": ("sample.pdf", pdf_bytes, "application/pdf")},
            )
            assert first_resp.status_code == 202
            first_item = first_resp.json()[0]
            assert first_item["deduplicated"] is False

            second_resp = await client.post(
                "/api/v1/documents/upload",
                headers=hdr,
                files={"files": ("sample.pdf", pdf_bytes, "application/pdf")},
            )
            assert second_resp.status_code == 202
            second_item = second_resp.json()[0]
            assert second_item["deduplicated"] is True
            assert second_item["document_id"] == first_item["document_id"]
    finally:
        await close_redis_client(redis_client)
