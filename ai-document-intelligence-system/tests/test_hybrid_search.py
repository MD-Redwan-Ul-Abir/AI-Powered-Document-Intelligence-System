"""Tests for hybrid keyword + semantic search, filtering, caching, and Alembic SQL."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from alembic.config import Config

from alembic import command
from app.db.models import Document, DocumentStatus, ExtractionRecord
from app.services.llm_clients import DeterministicHashEmbeddingClient

if TYPE_CHECKING:
    import pytest
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def _seed_searchable_documents(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Insert sample documents with embeddings and extracted metadata."""
    embedder = DeterministicHashEmbeddingClient(768)
    samples = [
        (
            "acme_cloud.pdf",
            "hash-acme",
            DocumentStatus.COMPLETED.value,
            "Acme Cloud Infrastructure Ltd managed PostgreSQL cluster USD 1320.00",
            "INV-2026-1001",
            "2026-11-15",
            "Acme Cloud Infrastructure Ltd.",
            Decimal("1320.00"),
            False,
        ),
        (
            "delta_office.pdf",
            "hash-delta",
            DocumentStatus.NEEDS_REVIEW.value,
            "Delta Office Supplies ergonomic desk chair invoice USD 580.00",
            "INV-2026-1002",
            "2026-11-18",
            "Delta Office Supplies Co.",
            Decimal("580.00"),
            True,
        ),
        (
            "zenith_fiber.csv",
            "hash-zenith",
            DocumentStatus.COMPLETED.value,
            "Zenith Fiber Internet broadband corporate fiber BDT 5750.00",
            "INV-2026-1004",
            "2026-11-22",
            "Zenith Fiber Internet",
            Decimal("5750.00"),
            False,
        ),
    ]

    async with session_factory() as session:
        for idx, (
            fname,
            sha,
            status,
            raw_text,
            inv_no,
            inv_date,
            supplier,
            total,
            needs_review,
        ) in enumerate(samples, start=1):
            vec = await embedder.embed_text(f"{fname} {supplier} {raw_text}")
            doc = Document(
                filename=fname,
                original_filename=fname,
                mime_type="application/pdf",
                detected_format="pdf" if fname.endswith(".pdf") else "csv",
                file_size_bytes=1024 * idx,
                sha256_hash=sha,
                storage_key=f"2026/11/28/{idx}/{fname}",
                status=status,
                raw_text=raw_text,
                search_vector=raw_text.lower(),
                embedding=vec,
            )
            session.add(doc)
            await session.flush()
            session.add(
                ExtractionRecord(
                    document_id=doc.id,
                    record_index=1,
                    source_location="page:1",
                    invoice_number=inv_no,
                    invoice_date=inv_date,
                    supplier_name=supplier,
                    currency="USD" if total < Decimal("2000") else "BDT",
                    total=total,
                    uncertain_fields=[],
                    is_valid=not needs_review,
                    needs_manual_review=needs_review,
                )
            )
        await session.commit()


async def test_hybrid_keyword_semantic_search_filters_and_cache(
    api_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify keyword, semantic, hybrid ranking, metadata filters, and Redis cache."""
    await _seed_searchable_documents(session_factory)

    # Hybrid search ranks Acme Cloud first
    resp1 = await api_client.post(
        "/api/v1/search",
        json={"query": "PostgreSQL cloud cluster", "mode": "hybrid"},
    )
    assert resp1.status_code == 200
    body1 = resp1.json()
    assert body1["cache_hit"] is False
    assert body1["total"] >= 1
    assert body1["items"][0]["invoice_number"] == "INV-2026-1001"

    # Identical query returns Redis cache hit
    resp2 = await api_client.post(
        "/api/v1/search",
        json={"query": "PostgreSQL cloud cluster", "mode": "hybrid"},
    )
    assert resp2.status_code == 200
    assert resp2.json()["cache_hit"] is True

    # Keyword search with needs_review=True filter
    kw_resp = await api_client.get(
        "/api/v1/search",
        params={"q": "ergonomic chair", "mode": "keyword", "needs_review": "true"},
    )
    assert kw_resp.status_code == 200
    kw_items = kw_resp.json()["items"]
    assert len(kw_items) == 1
    assert kw_items[0]["invoice_number"] == "INV-2026-1002"

    # Semantic search with supplier filter
    sem_resp = await api_client.post(
        "/api/v1/search",
        json={"query": "broadband fiber", "mode": "semantic", "supplier_name": "Zenith"},
    )
    assert sem_resp.status_code == 200
    sem_items = sem_resp.json()["items"]
    assert len(sem_items) == 1
    assert sem_items[0]["invoice_number"] == "INV-2026-1004"


def test_alembic_postgresql_offline_migration_generates_pgvector_ddl(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify Alembic migration generates PostgreSQL vector, GIN, and HNSW DDL cleanly."""
    cfg = Config("alembic.ini")
    cfg.set_main_option(
        "sqlalchemy.url",
        "postgresql+asyncpg://postgres:postgres@localhost:5432/doc_intelligence",
    )
    command.upgrade(cfg, "head", sql=True)
    ddl = capsys.readouterr().out
    assert "CREATE EXTENSION IF NOT EXISTS vector" in ddl
    assert "CREATE TABLE documents" in ddl
    assert "ix_documents_search_vector_gin" in ddl
    assert "ix_documents_embedding_hnsw" in ddl
    assert "CREATE TABLE reconciliation_records" in ddl
