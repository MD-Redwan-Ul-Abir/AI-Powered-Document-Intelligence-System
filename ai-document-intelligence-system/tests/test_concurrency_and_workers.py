"""Concurrency, SHA-256 deduplication, distributed lock, rate-limit, and Celery tests."""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING

import fakeredis.aioredis
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import get_dispatcher
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client, distributed_lock
from app.main import create_app
from app.services.ingestion_service import (
    QUEUE_HEAVY_PDF,
    QUEUE_HIGH_PRIORITY,
    IngestionService,
)
from app.services.llm_clients import DeterministicHashEmbeddingClient
from app.services.storage import LocalStorageBackend
from app.workers.celery_app import create_celery_app
from app.workers.tasks import execute_document_job_async
from document_pipeline.ingestion_guard import DocumentFormat
from tests.conftest import FakeJobDispatcher, MockInvoiceLLMClient, make_digital_pdf_bytes

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def test_concurrent_duplicate_uploads_deduplicate_safely(
    api_client: AsyncClient,
) -> None:
    """Verify simultaneous identical uploads resolve to one SHA-256 document."""
    pdf_bytes = make_digital_pdf_bytes(
        "CONCURRENT UPLOAD TEST\nInvoice Number: INV-CONC-1\nTotal: 100.00 USD"
    )

    async def _upload() -> dict[str, object]:
        resp = await api_client.post(
            "/api/v1/documents/upload",
            files={"files": ("concurrent.pdf", pdf_bytes, "application/pdf")},
        )
        assert resp.status_code == 202
        return dict(resp.json()[0])

    results = await asyncio.gather(*[_upload() for _ in range(5)])
    doc_ids = {item["document_id"] for item in results}
    assert len(doc_ids) == 1
    dedup_count = sum(1 for item in results if item["deduplicated"] is True)
    assert dedup_count >= 4

    list_resp = await api_client.get("/api/v1/documents")
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1


async def test_distributed_lock_and_worker_idempotency(
    api_client: AsyncClient,
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    """Verify Redis distributed lock skips duplicate execution and completed jobs skip."""
    pdf_bytes = make_digital_pdf_bytes(
        "LOCK TEST\nInvoice Number: INV-2026-1001\nSupplier: Acme Cloud\nTotal: 1320.00 USD"
    )
    upload_resp = await api_client.post(
        "/api/v1/documents/upload",
        files={"files": ("lock_test.pdf", pdf_bytes, "application/pdf")},
    )
    payload = upload_resp.json()[0]
    doc_id = uuid.UUID(payload["document_id"])
    job_id = uuid.UUID(payload["job_id"])

    # Simulate another worker currently holding the lock
    async with distributed_lock(fake_redis, f"lock:doc:{doc_id}", ttl_seconds=60):
        outcome = await execute_document_job_async(
            document_id=doc_id,
            job_id=job_id,
            session_factory=session_factory,
            redis=fake_redis,
            settings=test_settings,
            llm_client=MockInvoiceLLMClient(),
            embedding_provider=DeterministicHashEmbeddingClient(768),
        )
        assert outcome == "locked_skipped"

    # Once lock is released, execution proceeds and completes
    completed = await execute_document_job_async(
        document_id=doc_id,
        job_id=job_id,
        session_factory=session_factory,
        redis=fake_redis,
        settings=test_settings,
        llm_client=MockInvoiceLLMClient(),
        embedding_provider=DeterministicHashEmbeddingClient(768),
    )
    assert completed == "completed"

    # Re-delivering the same completed job is idempotent
    second_run = await execute_document_job_async(
        document_id=doc_id,
        job_id=job_id,
        session_factory=session_factory,
        redis=fake_redis,
        settings=test_settings,
        llm_client=MockInvoiceLLMClient(),
        embedding_provider=DeterministicHashEmbeddingClient(768),
    )
    assert second_run == "already_completed"


async def test_celery_queue_routing_and_heavy_pdf_threshold(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify heavy PDF queue routing and Celery resilience settings."""
    async with session_factory() as session:
        service = IngestionService(
            session=session,
            storage=LocalStorageBackend(test_settings.storage_local_path),
            dispatcher=FakeJobDispatcher(),
            settings=test_settings,
        )
        assert (
            service.select_queue(detected_format=DocumentFormat.PDF, size_bytes=10_000_000)
            == QUEUE_HEAVY_PDF
        )
        assert (
            service.select_queue(detected_format=DocumentFormat.PDF, size_bytes=100_000)
            == QUEUE_HIGH_PRIORITY
        )
        assert (
            service.select_queue(detected_format=DocumentFormat.XLSX, size_bytes=10_000_000)
            == QUEUE_HIGH_PRIORITY
        )

    celery_instance = create_celery_app(test_settings)
    assert celery_instance.conf.task_acks_late is True
    assert celery_instance.conf.worker_prefetch_multiplier == 1
    queue_names = {q.name for q in celery_instance.conf.task_queues}
    assert queue_names == {"high_priority", "heavy_pdf"}


async def test_sliding_window_rate_limiter_returns_429(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify Redis rate limiter enforces per-minute quota with HTTP 429 + Retry-After."""
    tight_settings = test_settings.model_copy(
        update={"rate_limit_enabled": True, "rate_limit_requests_per_minute": 3}
    )
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=tight_settings,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: tight_settings
    app.dependency_overrides[get_dispatcher] = lambda: FakeJobDispatcher()

    try:
        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                for _ in range(3):
                    ok = await client.get("/api/v1/documents")
                    assert ok.status_code == 200
                blocked = await client.get("/api/v1/documents")
                assert blocked.status_code == 429
                assert blocked.json()["error_code"] == "RATE_LIMIT_EXCEEDED"
                assert "Retry-After" in blocked.headers
    finally:
        await close_redis_client(redis_client)
