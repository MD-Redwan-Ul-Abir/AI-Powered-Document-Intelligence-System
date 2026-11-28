"""Hybrid keyword (PostgreSQL tsvector/trigram) and semantic (pgvector) search service."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import Float as SAFloat
from sqlalchemy import and_, cast, func, literal, or_, select
from sqlalchemy.orm import selectinload

from app.core.redis import cache_get_json, cache_set_json
from app.core.security import AccessScope, build_unrestricted_scope, escape_ilike_pattern
from app.db.models import Document, ExtractionRecord
from app.schemas.api_requests import HybridSearchRequest, SearchMode
from app.schemas.api_responses import HybridSearchResponse, SearchHitResponse

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.redis import RedisClient
    from app.services.llm_clients import EmbeddingProvider

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute bounded cosine similarity between two equal-length vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _make_snippet(raw_text: str | None, query: str) -> str | None:
    """Extract a short snippet centered around the first matching query term."""
    if not raw_text:
        return None
    lowered = raw_text.lower()
    for term in _TOKEN_RE.findall(query.lower()):
        idx = lowered.find(term)
        if idx != -1:
            start = max(0, idx - 60)
            end = min(len(raw_text), idx + 140)
            return raw_text[start:end].replace("\n", " ").strip()
    return raw_text[:180].replace("\n", " ").strip()


def _keyword_score_portable(doc: Document, terms: list[str]) -> float:
    """Compute normalized keyword score across filename, raw_text, and extracted fields."""
    if not terms:
        return 0.0
    haystack_parts = [doc.filename, doc.raw_text or ""]
    for ext in doc.extractions:
        for val in (ext.invoice_number, ext.supplier_name, ext.customer_name):
            if val:
                haystack_parts.append(val)
    haystack = " ".join(haystack_parts).lower()
    matched = sum(1 for term in terms if term in haystack)
    return matched / float(len(terms))


class SearchService:
    """Executes filtered hybrid keyword + semantic search with Redis caching."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        embedding_provider: EmbeddingProvider,
        redis: RedisClient | None = None,
        cache_ttl_seconds: int = 120,
    ) -> None:
        """Inject DB session, embedding generator, and optional Redis cache."""
        self._session = session
        self._embedding_provider = embedding_provider
        self._redis = redis
        self._cache_ttl = cache_ttl_seconds

    async def search(
        self,
        request: HybridSearchRequest,
        *,
        scope: AccessScope | None = None,
    ) -> HybridSearchResponse:
        """Run keyword, semantic, or hybrid search strictly within caller AccessScope."""
        eff_scope = scope or build_unrestricted_scope()
        cache_key = self._build_cache_key(request, scope=eff_scope)
        if self._redis is not None:
            cached = await cache_get_json(self._redis, cache_key)
            if cached is not None:
                response = HybridSearchResponse.model_validate(cached)
                return response.model_copy(update={"cache_hit": True})

        bind = self._session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else "sqlite"

        query_vec: list[float] | None = None
        if request.mode in (SearchMode.SEMANTIC, SearchMode.HYBRID):
            query_vec = await self._embedding_provider.embed_text(request.query)

        if dialect_name == "postgresql":
            hits, total = await self._search_postgresql(request, query_vec, scope=eff_scope)
        else:
            hits, total = await self._search_portable(request, query_vec, scope=eff_scope)

        result = HybridSearchResponse(
            query=request.query,
            mode=request.mode.value,
            total=total,
            limit=request.limit,
            offset=request.offset,
            cache_hit=False,
            items=hits,
        )
        if self._redis is not None:
            await cache_set_json(
                self._redis,
                cache_key,
                result.model_dump(mode="json"),
                ttl_seconds=self._cache_ttl,
            )
        return result

    def _build_cache_key(
        self,
        request: HybridSearchRequest,
        *,
        scope: AccessScope,
    ) -> str:
        """Hash normalized search parameters with caller scope into a deterministic Redis key."""
        payload = json.dumps(request.model_dump(mode="json"), sort_keys=True)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
        return f"search:{scope.cache_namespace}:{digest}"

    def _apply_common_filters(
        self,
        stmt: Any,
        request: HybridSearchRequest,
        *,
        scope: AccessScope,
    ) -> Any:
        """Apply scope, soft-delete, status, supplier, review flag, and date range filters."""
        for clause in scope.scope_filters(Document):
            stmt = stmt.where(clause)

        if request.status is not None:
            stmt = stmt.where(Document.status == request.status.value)

        ext_filters: list[Any] = [ExtractionRecord.deleted_at.is_(None)]
        has_user_ext_filter = False
        if request.supplier_name is not None:
            ext_filters.append(
                ExtractionRecord.supplier_name.ilike(
                    f"%{escape_ilike_pattern(request.supplier_name)}%",
                    escape="\\",
                )
            )
            has_user_ext_filter = True
        if request.needs_review is not None:
            ext_filters.append(ExtractionRecord.needs_manual_review == request.needs_review)
            has_user_ext_filter = True
        if request.date_from is not None:
            ext_filters.append(ExtractionRecord.invoice_date >= request.date_from)
            has_user_ext_filter = True
        if request.date_to is not None:
            ext_filters.append(ExtractionRecord.invoice_date <= request.date_to)
            has_user_ext_filter = True

        if has_user_ext_filter:
            stmt = stmt.where(Document.extractions.any(and_(*ext_filters)))
        return stmt

    async def _search_postgresql(
        self,
        request: HybridSearchRequest,
        query_vec: list[float] | None,
        *,
        scope: AccessScope,
    ) -> tuple[list[SearchHitResponse], int]:
        """Execute native PostgreSQL tsvector + pgvector cosine hybrid query."""
        ts_query = func.plainto_tsquery("english", request.query)
        kw_rank = (
            func.coalesce(func.ts_rank_cd(Document.search_vector, ts_query), 0.0)
            if request.mode in (SearchMode.KEYWORD, SearchMode.HYBRID)
            else literal(0.0)
        )
        sem_sim = (
            func.greatest(
                0.0,
                1.0 - cast(Document.embedding.op("<=>")(query_vec), SAFloat),
            )
            if query_vec is not None and request.mode in (SearchMode.SEMANTIC, SearchMode.HYBRID)
            else literal(0.0)
        )
        alpha = (
            request.semantic_weight
            if request.mode == SearchMode.HYBRID
            else (1.0 if request.mode == SearchMode.SEMANTIC else 0.0)
        )
        combined = (alpha * sem_sim) + ((1.0 - alpha) * kw_rank)

        stmt = select(
            Document,
            kw_rank.label("kw_score"),
            sem_sim.label("sem_score"),
            combined.label("score"),
            func.count().over().label("total_count"),
        ).options(selectinload(Document.extractions))
        stmt = self._apply_common_filters(stmt, request, scope=scope)
        if request.mode == SearchMode.KEYWORD:
            stmt = stmt.where(
                or_(
                    Document.search_vector.op("@@")(ts_query),
                    Document.raw_text.ilike(
                        f"%{escape_ilike_pattern(request.query)}%",
                        escape="\\",
                    ),
                )
            )

        paged = (
            await self._session.execute(
                stmt.order_by(combined.desc()).limit(request.limit).offset(request.offset)
            )
        ).all()
        total = int(paged[0][4]) if paged else 0

        hits = [
            self._to_hit(
                doc=row[0],
                query=request.query,
                keyword_score=round(float(row[1] or 0.0), 4),
                semantic_score=round(float(row[2] or 0.0), 4),
                combined_score=round(float(row[3] or 0.0), 4),
            )
            for row in paged
        ]
        return hits, total

    async def _search_portable(
        self,
        request: HybridSearchRequest,
        query_vec: list[float] | None,
        *,
        scope: AccessScope,
    ) -> tuple[list[SearchHitResponse], int]:
        """Portable async hybrid search implementation for non-PostgreSQL dialects."""
        stmt = select(Document).options(selectinload(Document.extractions))
        stmt = self._apply_common_filters(stmt, request, scope=scope)
        docs = list((await self._session.execute(stmt)).scalars().all())

        terms = _TOKEN_RE.findall(request.query.lower())
        alpha = (
            request.semantic_weight
            if request.mode == SearchMode.HYBRID
            else (1.0 if request.mode == SearchMode.SEMANTIC else 0.0)
        )

        scored: list[SearchHitResponse] = []
        for doc in docs:
            kw_score = (
                _keyword_score_portable(doc, terms)
                if request.mode in (SearchMode.KEYWORD, SearchMode.HYBRID)
                else 0.0
            )
            sem_score = (
                cosine_similarity(query_vec, doc.embedding)
                if query_vec is not None
                and doc.embedding is not None
                and request.mode in (SearchMode.SEMANTIC, SearchMode.HYBRID)
                else 0.0
            )
            if request.mode == SearchMode.KEYWORD and kw_score == 0.0:
                continue
            combined_score = (alpha * sem_score) + ((1.0 - alpha) * kw_score)
            if combined_score <= 0.0 and request.mode != SearchMode.SEMANTIC:
                continue
            scored.append(
                self._to_hit(
                    doc=doc,
                    query=request.query,
                    keyword_score=round(kw_score, 4),
                    semantic_score=round(sem_score, 4),
                    combined_score=round(combined_score, 4),
                )
            )

        scored.sort(key=lambda item: item.combined_score, reverse=True)
        total = len(scored)
        return scored[request.offset : request.offset + request.limit], total

    def _to_hit(
        self,
        *,
        doc: Document,
        query: str,
        keyword_score: float,
        semantic_score: float,
        combined_score: float,
    ) -> SearchHitResponse:
        """Project ORM Document + primary ExtractionRecord into a SearchHitResponse."""
        primary = doc.extractions[0] if doc.extractions else None
        return SearchHitResponse(
            document_id=doc.id,
            filename=doc.filename,
            status=doc.status,
            detected_format=doc.detected_format,
            invoice_number=primary.invoice_number if primary else None,
            invoice_date=primary.invoice_date if primary else None,
            supplier_name=primary.supplier_name if primary else None,
            total=primary.total if primary else None,
            needs_manual_review=any(ext.needs_manual_review for ext in doc.extractions),
            keyword_score=keyword_score,
            semantic_score=semantic_score,
            combined_score=combined_score,
            snippet=_make_snippet(doc.raw_text, query),
        )
