"""Phase 4 hardening tests: DTO validation, batch atomicity, security headers, locks, and ops."""

from __future__ import annotations

import asyncio
import uuid
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from ai_engine.extractor import (
    ExtractionError,
    ExtractorConfig,
    InvoiceExtractor,
    TransientExtractionError,
    TransientLLMError,
)
from alembic import command
from app.api.dependencies import get_dispatcher, get_embedding_provider
from app.core.config import Settings, get_settings
from app.core.redis import distributed_lock
from app.core.security import escape_ilike_pattern
from app.db.base import Base
from app.db.models import Document, DocumentStatus, ExtractionRecord
from app.db.session import create_async_engine_from_url, create_session_factory
from app.main import create_app
from app.schemas.api_requests import (
    HybridSearchRequest,
    LineItemCorrectionInput,
    ManualCorrectionRequest,
    ReconcileRunRequest,
    ReconciliationReviewRequest,
)
from app.services.llm_clients import DeterministicHashEmbeddingClient
from app.services.storage import LocalStorageBackend
from app.workers.tasks import process_document_task
from document_pipeline.exceptions import CorruptedFileError, DocumentProcessingError
from document_pipeline.ingestion_guard import validate_ingested_file
from tests.conftest import FakeJobDispatcher, make_digital_pdf_bytes

if TYPE_CHECKING:
    import fakeredis.aioredis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def test_request_dto_bounds_and_date_validation() -> None:
    """Verify max_length list/string caps and YYYY-MM-DD range validation on DTOs."""
    valid_correction = ManualCorrectionRequest(
        expected_version=1,
        invoice_number="INV-100",
        supplier_name="Acme Corp",
        line_items=[LineItemCorrectionInput(description="Widget", amount=Decimal("10.00"))],
    )
    assert valid_correction.invoice_number == "INV-100"

    with pytest.raises(ValidationError):
        ManualCorrectionRequest(expected_version=1, invoice_number="x" * 129)

    with pytest.raises(ValidationError):
        ManualCorrectionRequest(expected_version=1, supplier_name="x" * 256)

    with pytest.raises(ValidationError):
        ManualCorrectionRequest(expected_version=1, resolution_note="x" * 2001)

    with pytest.raises(ValidationError):
        ManualCorrectionRequest(
            expected_version=1,
            line_items=[LineItemCorrectionInput(description="x") for _ in range(501)],
        )

    with pytest.raises(ValidationError):
        ReconciliationReviewRequest(needs_manual_review=False, resolution_note="x" * 2001)

    with pytest.raises(ValidationError):
        ReconcileRunRequest(document_ids=[uuid.uuid4() for _ in range(201)])

    with pytest.raises(ValidationError):
        HybridSearchRequest(query="invoice", date_from="2026/11/01")

    with pytest.raises(ValidationError):
        HybridSearchRequest(query="invoice", date_from="2026-02-30")

    with pytest.raises(ValidationError):
        HybridSearchRequest(query="invoice", date_from="2026-12-01", date_to="2026-11-01")

    valid_search = HybridSearchRequest(
        query="invoice",
        date_from="2026-11-01",
        date_to="2026-11-30",
    )
    assert valid_search.date_from == "2026-11-01"
    assert valid_search.date_to == "2026-11-30"


async def test_api_dto_and_search_date_validation_http_422(
    api_client: AsyncClient,
) -> None:
    """Verify GET/POST search date checks and bounded DTO fields return HTTP 422."""
    bad_get_date = await api_client.get(
        "/api/v1/search",
        params={"q": "invoice", "date_from": "2026-13-45"},
    )
    assert bad_get_date.status_code == 422

    bad_get_range = await api_client.get(
        "/api/v1/search",
        params={"q": "invoice", "date_from": "2026-12-01", "date_to": "2026-11-01"},
    )
    assert bad_get_range.status_code == 422

    bad_post_range = await api_client.post(
        "/api/v1/search",
        json={"query": "invoice", "date_from": "2026-12-01", "date_to": "2026-11-01"},
    )
    assert bad_post_range.status_code == 422

    too_many_recon_ids = await api_client.post(
        "/api/v1/reconciliation/run",
        json={"document_ids": [str(uuid.uuid4()) for _ in range(201)]},
    )
    assert too_many_recon_ids.status_code == 422

    oversized_recon_note = await api_client.patch(
        f"/api/v1/reconciliation/{uuid.uuid4()}/review",
        json={"needs_manual_review": False, "resolution_note": "x" * 2001},
    )
    assert oversized_recon_note.status_code == 422

    oversized_patch = await api_client.patch(
        f"/api/v1/extractions/{uuid.uuid4()}",
        json={"expected_version": 1, "supplier_name": "x" * 256},
    )
    assert oversized_patch.status_code == 422


async def test_ilike_wildcard_escaping_prevents_wildcard_injection(
    api_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify literal %, _, and backslash are escaped cleanly in ILIKE filters."""
    assert escape_ilike_pattern("100%_a\\b") == "100\\%\\_a\\\\b"

    embedder = DeterministicHashEmbeddingClient(768)
    doc_a_id = uuid.uuid4()
    doc_b_id = uuid.uuid4()
    text = "invoice vendor lookup shared corpus entry"
    vec = await embedder.embed_text(text)

    async with session_factory() as session:
        session.add_all(
            [
                Document(
                    id=doc_a_id,
                    filename="vendor_a.pdf",
                    original_filename="vendor_a.pdf",
                    mime_type="application/pdf",
                    detected_format="pdf",
                    file_size_bytes=512,
                    sha256_hash="a" * 64,
                    storage_key="2026/11/28/a/vendor_a.pdf",
                    status=DocumentStatus.COMPLETED.value,
                    raw_text=text,
                    search_vector=text,
                    embedding=vec,
                ),
                Document(
                    id=doc_b_id,
                    filename="vendor_b.pdf",
                    original_filename="vendor_b.pdf",
                    mime_type="application/pdf",
                    detected_format="pdf",
                    file_size_bytes=512,
                    sha256_hash="b" * 64,
                    storage_key="2026/11/28/b/vendor_b.pdf",
                    status=DocumentStatus.COMPLETED.value,
                    raw_text=text,
                    search_vector=text,
                    embedding=vec,
                ),
                ExtractionRecord(
                    document_id=doc_a_id,
                    record_index=0,
                    invoice_number="INV_100%A",
                    invoice_date="2026-11-15",
                    supplier_name="100% Real Vendor_A",
                    total=Decimal("100.00"),
                ),
                ExtractionRecord(
                    document_id=doc_b_id,
                    record_index=0,
                    invoice_number="INV-999",
                    invoice_date="2026-11-15",
                    supplier_name="Acme Corp",
                    total=Decimal("200.00"),
                ),
            ]
        )
        await session.commit()

    by_percent = await api_client.get("/api/v1/extractions", params={"supplier_name": "%"})
    assert by_percent.status_code == 200
    assert by_percent.json()["total"] == 1
    assert by_percent.json()["items"][0]["supplier_name"] == "100% Real Vendor_A"

    by_underscore = await api_client.get("/api/v1/extractions", params={"invoice_number": "_"})
    assert by_underscore.status_code == 200
    assert by_underscore.json()["total"] == 1
    assert by_underscore.json()["items"][0]["invoice_number"] == "INV_100%A"

    search_percent = await api_client.get(
        "/api/v1/search",
        params={"q": "vendor", "mode": "keyword", "supplier_name": "%"},
    )
    assert search_percent.status_code == 200
    assert search_percent.json()["total"] == 1
    assert search_percent.json()["items"][0]["supplier_name"] == "100% Real Vendor_A"


async def test_batch_upload_max_files_and_atomic_rollback(
    tmp_path: Path,
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    """Verify batch file cap, corrupted-file rollback, and catch-all 500 dispatcher rollback."""
    settings = Settings(
        environment="test",
        debug=False,
        database_url_override=f"sqlite+aiosqlite:///{tmp_path / 'batch.db'}",
        storage_local_path=tmp_path / "uploads",
        auth_enabled=False,
        max_upload_batch_files=2,
    )
    engine = create_async_engine_from_url(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    dispatcher = FakeJobDispatcher()

    app = create_app(
        settings=settings,
        session_factory_override=factory,
        redis_override=fake_redis,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_dispatcher] = lambda: dispatcher
    app.dependency_overrides[get_embedding_provider] = lambda: DeterministicHashEmbeddingClient(768)

    pdf1 = make_digital_pdf_bytes("Invoice One INV-B1 Total 10.00")
    pdf2 = make_digital_pdf_bytes("Invoice Two INV-B2 Total 20.00")
    pdf3 = make_digital_pdf_bytes("Invoice Three INV-B3 Total 30.00")

    try:
        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app, raise_app_exceptions=False)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                too_many = await client.post(
                    "/api/v1/documents/upload",
                    files=[
                        ("files", ("one.pdf", pdf1, "application/pdf")),
                        ("files", ("two.pdf", pdf2, "application/pdf")),
                        ("files", ("three.pdf", pdf3, "application/pdf")),
                    ],
                )
                assert too_many.status_code == 400
                assert "exceeds maximum" in too_many.json()["detail"]
                assert list((tmp_path / "uploads").rglob("*.pdf")) == []
                assert dispatcher.dispatched == []

                partial_bad = await client.post(
                    "/api/v1/documents/upload",
                    files=[
                        ("files", ("good.pdf", pdf1, "application/pdf")),
                        ("files", ("corrupt.pdf", b"not-a-pdf-payload", "application/pdf")),
                    ],
                )
                assert partial_bad.status_code == 400
                assert partial_bad.json()["error_code"] == "CORRUPTED_FILE"
                assert list((tmp_path / "uploads").rglob("*.pdf")) == []
                assert dispatcher.dispatched == []
                assert (await client.get("/api/v1/documents")).json()["total"] == 0

                class _FailingSecondDispatcher(FakeJobDispatcher):
                    def __init__(self) -> None:
                        super().__init__()
                        self._calls = 0

                    def dispatch_document(
                        self,
                        *,
                        document_id: str,
                        job_id: str,
                        queue_name: str,
                    ) -> str:
                        self._calls += 1
                        if self._calls >= 2:
                            raise RuntimeError("Simulated broker outage with raw secret=abc123")
                        return super().dispatch_document(
                            document_id=document_id,
                            job_id=job_id,
                            queue_name=queue_name,
                        )

                app.dependency_overrides[get_dispatcher] = lambda: _FailingSecondDispatcher()
                broker_fail = await client.post(
                    "/api/v1/documents/upload",
                    files=[
                        ("files", ("first.pdf", pdf1, "application/pdf")),
                        ("files", ("second.pdf", pdf2, "application/pdf")),
                    ],
                )
                assert broker_fail.status_code == 500
                assert broker_fail.json()["error_code"] == "INTERNAL_SERVER_ERROR"
                assert "abc123" not in broker_fail.json()["detail"]
                assert list((tmp_path / "uploads").rglob("*.pdf")) == []
                assert (await client.get("/api/v1/documents")).json()["total"] == 0
    finally:
        await engine.dispose()


async def test_xlsx_zip_bomb_guard_and_storage_is_relative_to(tmp_path: Path) -> None:
    """Verify XLSX zip-bomb limits raise CorruptedFileError and storage blocks traversal."""
    bomb_path = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/sharedStrings.xml", b"A" * (11 * 1024 * 1024))

    with pytest.raises(CorruptedFileError, match="compression ratio"):
        validate_ingested_file(bomb_path)

    many_entries_path = tmp_path / "many_entries.xlsx"
    with zipfile.ZipFile(many_entries_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
        for idx in range(10_005):
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", "")

    with pytest.raises(CorruptedFileError, match="too many entries"):
        validate_ingested_file(many_entries_path)

    backend = LocalStorageBackend(tmp_path / "vault")
    with pytest.raises(DocumentProcessingError, match="Unsafe storage key"):
        await backend.resolve_path("../../etc/passwd")

    with pytest.raises(DocumentProcessingError, match="Unsafe storage key"):
        await backend.resolve_path("../vault_sibling/secret.txt")


async def test_cors_and_security_headers(api_client: AsyncClient) -> None:
    """Verify tightened CORS methods/headers and defensive HTTP response security headers."""
    preflight = await api_client.options(
        "/api/v1/health/live",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert preflight.status_code == 200
    allow_methods = preflight.headers.get("access-control-allow-methods", "")
    allow_headers = preflight.headers.get("access-control-allow-headers", "")
    assert "*" not in allow_methods
    assert "*" not in allow_headers
    assert "DELETE" in allow_methods
    assert "Authorization" in allow_headers

    live = await api_client.get("/api/v1/health/live")
    assert live.status_code == 200
    assert live.headers.get("x-content-type-options") == "nosniff"
    assert live.headers.get("x-frame-options") == "DENY"
    assert live.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    assert live.headers.get("x-correlation-id")


def test_transient_extraction_error_and_celery_autoretry() -> None:
    """Verify exhausted transient LLM calls raise TransientExtractionError for Celery retry."""

    class _AlwaysTransientClient:
        def extract_structured(self, **kwargs: Any) -> dict[str, Any]:
            raise TransientLLMError("Upstream 503 rate limited")

    transient_extractor = InvoiceExtractor(
        _AlwaysTransientClient(),
        config=ExtractorConfig(
            max_retries=2,
            backoff_min_seconds=0.0,
            backoff_max_seconds=0.0,
            fallback_model_name="gemini-3.5-flash-lite",
        ),
    )
    with pytest.raises(TransientExtractionError) as exc_info:
        transient_extractor.extract("Invoice text INV-1")

    assert isinstance(exc_info.value, ExtractionError)
    assert isinstance(exc_info.value, TransientLLMError)
    assert TransientExtractionError in process_document_task.autoretry_for

    class _InvalidPayloadClient:
        def extract_structured(self, **kwargs: Any) -> dict[str, Any]:
            return {"line_items": "invalid-not-a-list"}

    invalid_extractor = InvoiceExtractor(
        _InvalidPayloadClient(),
        config=ExtractorConfig(
            max_retries=2,
            backoff_min_seconds=0.0,
            backoff_max_seconds=0.0,
            fallback_model_name=None,
        ),
    )
    with pytest.raises(ExtractionError) as perm_exc:
        invalid_extractor.extract("Invoice text INV-2")

    assert not isinstance(perm_exc.value, TransientLLMError)


async def test_distributed_lock_atomic_watch_release_and_auto_renew(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    """Verify WATCH-based CAS release preserves foreign owners and auto_renew extends TTL."""
    lock_key = "lock:phase4:renew"
    async with distributed_lock(
        fake_redis,
        lock_key,
        ttl_seconds=1,
        auto_renew=True,
        renew_interval_seconds=0.15,
    ) as owner_token:
        assert owner_token
        await asyncio.sleep(1.15)
        assert await fake_redis.get(lock_key) == owner_token

    assert await fake_redis.get(lock_key) is None

    hijacked_key = "lock:phase4:cas"
    async with distributed_lock(fake_redis, hijacked_key, ttl_seconds=30):
        await fake_redis.set(hijacked_key, "another-worker-token", ex=30)

    assert await fake_redis.get(hijacked_key) == "another-worker-token"


def test_alembic_0004_upgrade_downgrade_and_pg_ddl(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify migration 0004 B-tree lifecycle on SQLite and pg_trgm GIN DDL for PostgreSQL."""
    db_path = tmp_path / "mig_0004.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")

    script_dir = ScriptDirectory.from_config(cfg)
    for rev in script_dir.walk_revisions():
        assert len(rev.revision) <= 32, (
            f"Alembic revision '{rev.revision}' exceeds VARCHAR(32) PostgreSQL default."
        )

    command.upgrade(cfg, "head")
    sync_engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        inspector = sa.inspect(sync_engine)
        doc_indexes = {idx["name"] for idx in inspector.get_indexes("documents")}
        ext_indexes = {idx["name"] for idx in inspector.get_indexes("extraction_records")}
        recon_indexes = {idx["name"] for idx in inspector.get_indexes("reconciliation_records")}
        audit_indexes = {idx["name"] for idx in inspector.get_indexes("audit_logs")}

        assert "ix_documents_created_at" in doc_indexes
        assert "ix_extraction_records_invoice_date" in ext_indexes
        assert "ix_reconciliation_records_source_document_id" in recon_indexes
        assert "ix_audit_logs_document_id" in audit_indexes
    finally:
        sync_engine.dispose()

    command.downgrade(cfg, "0003_isolation_soft_deletes")
    command.upgrade(cfg, "head")

    pg_cfg = Config("alembic.ini")
    pg_cfg.set_main_option(
        "sqlalchemy.url",
        "postgresql+asyncpg://postgres:postgres@localhost:5432/doc_intelligence",
    )
    capsys.readouterr()
    command.upgrade(pg_cfg, "head", sql=True)
    ddl = capsys.readouterr().out
    assert "ix_extraction_records_supplier_trgm" in ddl
    assert "ix_extraction_records_invnum_trgm" in ddl
    assert "ix_documents_raw_text_trgm" in ddl
    assert "gin_trgm_ops" in ddl


def test_docker_hardening_and_legacy_cleanup() -> None:
    """Verify non-root Dockerfile user, Compose Redis auth/healthchecks, and legacy cleanup."""
    root = Path(__file__).resolve().parents[1]

    dockerfile_text = (root / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER appuser" in dockerfile_text
    assert dockerfile_text.rindex("USER appuser") > dockerfile_text.rindex("COPY ")

    compose_text = (root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "--requirepass" in compose_text
    assert "REDISCLI_AUTH=" in compose_text
    assert "127.0.0.1:" in compose_text
    assert compose_text.count("healthcheck:") >= 5

    assert not (root / "backend" / "app").exists()
    assert not (root / "database" / "models").exists()
    assert not (root / "database" / "migrations").exists()
