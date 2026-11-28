"""Shared pytest fixtures and dependency mocks for async API, worker, and DB tests."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import fakeredis.aioredis
import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import get_dispatcher, get_embedding_provider
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client
from app.db.base import Base
from app.db.session import create_async_engine_from_url, create_session_factory
from app.main import create_app
from app.services.llm_clients import DeterministicHashEmbeddingClient

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class FakeJobDispatcher:
    """In-memory JobDispatcher recording enqueued Celery jobs during tests."""

    def __init__(self) -> None:
        """Initialize recorded dispatches list."""
        self.dispatched: list[tuple[str, str, str]] = []

    def dispatch_document(
        self,
        *,
        document_id: str,
        job_id: str,
        queue_name: str,
    ) -> str:
        """Record dispatch details and return a deterministic synthetic task ID."""
        self.dispatched.append((document_id, job_id, queue_name))
        return f"task-{uuid.uuid4().hex[:12]}"


class MockInvoiceLLMClient:
    """Deterministic LLM client mock returning structured invoice payloads."""

    def __init__(self, payload: dict[str, Any] | None = None) -> None:
        """Store optional fixed payload to return for extraction calls."""
        self._payload = payload

    def extract_structured(
        self,
        *,
        user_prompt: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Return configured payload or parse simple fields from prompt."""
        if self._payload is not None:
            return dict(self._payload)
        if "INV-2026-1002" in user_prompt:
            return {
                "invoice_number": "INV-2026-1002",
                "invoice_date": "2026-11-18",
                "supplier_name": "Delta Office Supplies Co.",
                "customer_name": None,
                "currency": "USD",
                "subtotal": "500.00",
                "tax": "50.00",
                "total": "580.00",
                "line_items": [
                    {
                        "description": "Ergonomic Desk Chair",
                        "quantity": "2",
                        "unit_price": "250.00",
                        "amount": "500.00",
                    }
                ],
                "uncertain_fields": [],
            }
        return {
            "invoice_number": "INV-2026-1001",
            "invoice_date": "2026-11-15",
            "supplier_name": "Acme Cloud Infrastructure Ltd.",
            "customer_name": "Care Guide Operational Support",
            "currency": "USD",
            "subtotal": "1200.00",
            "tax": "120.00",
            "total": "1320.00",
            "line_items": [],
            "uncertain_fields": [],
        }


def make_digital_pdf_bytes(text: str) -> bytes:
    """Create valid in-memory PDF bytes containing native text."""
    doc = pymupdf.open()  # type: ignore[no-untyped-call]
    page = doc.new_page()
    page.insert_text((72, 72), text)
    pdf_bytes = bytes(doc.tobytes())  # type: ignore[no-untyped-call]
    doc.close()  # type: ignore[no-untyped-call]
    return pdf_bytes


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Build isolated test Settings backed by temp disk storage and temp async SQLite."""
    db_path = tmp_path / "test.db"
    return Settings(
        environment="test",
        database_url_override=f"sqlite+aiosqlite:///{db_path}",
        storage_local_path=tmp_path / "uploads",
        auth_enabled=False,
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=100,
        redis_cache_ttl_seconds=60,
        heavy_pdf_size_threshold_bytes=5_000_000,
    )


@pytest.fixture
async def session_factory(
    test_settings: Settings,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Create an async SQLite in-memory database and dispose after each test."""
    engine = create_async_engine_from_url(test_settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture
async def fake_redis() -> AsyncIterator[fakeredis.aioredis.FakeRedis]:
    """Provide an isolated async FakeRedis instance per test."""
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await close_redis_client(client)


@pytest.fixture
def fake_dispatcher() -> FakeJobDispatcher:
    """Provide an in-memory JobDispatcher."""
    return FakeJobDispatcher()


@pytest.fixture
async def api_client(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    fake_redis: fakeredis.aioredis.FakeRedis,
    fake_dispatcher: FakeJobDispatcher,
) -> AsyncIterator[AsyncClient]:
    """Provide an AsyncClient wired to the FastAPI app with test overrides."""
    app = create_app(
        settings=test_settings,
        session_factory_override=session_factory,
        redis_override=fake_redis,
    )
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_dispatcher] = lambda: fake_dispatcher
    app.dependency_overrides[get_embedding_provider] = lambda: DeterministicHashEmbeddingClient(768)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
