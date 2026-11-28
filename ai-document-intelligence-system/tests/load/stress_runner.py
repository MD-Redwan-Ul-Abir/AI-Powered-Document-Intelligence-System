"""Repeatable async Ready-Steady-Stress load & contention runner for FastAPI backend."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import fakeredis.aioredis
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.api.dependencies import get_dispatcher, get_embedding_provider
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client
from app.db.base import Base
from app.db.session import create_async_engine_from_url, create_session_factory
from app.main import create_app
from app.services.llm_clients import DeterministicHashEmbeddingClient
from app.workers.tasks import execute_document_job_async
from tests.conftest import FakeJobDispatcher, MockInvoiceLLMClient, make_digital_pdf_bytes

logger = logging.getLogger(__name__)


class StageMetrics(BaseModel):
    """Aggregated latency, throughput, and status-code metrics for a load stage."""

    stage_name: str
    concurrency: int
    total_requests: int
    duration_seconds: float
    rps: float
    success_rate_percent: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    status_counts: dict[int, int]


class ContentionMetrics(BaseModel):
    """Metrics for concurrent optimistic-locking PATCH contention."""

    total_concurrent_patches: int
    succeeded_200: int
    conflicts_409: int
    other_statuses: dict[int, int]
    final_version: int


class LoadSuiteReport(BaseModel):
    """Full Ready-Steady-Stress benchmark summary."""

    stages: list[StageMetrics]
    optimistic_lock_contention: ContentionMetrics
    rate_limit_429_triggered: int


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Compute percentile from a sorted list of latency milliseconds."""
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, max(0, round((pct / 100.0) * (len(sorted_values) - 1))))
    return round(sorted_values[index], 2)


async def _run_concurrent_stage(
    *,
    stage_name: str,
    total_requests: int,
    concurrency: int,
    request_fn: Any,
) -> StageMetrics:
    """Execute total_requests bounded by an asyncio.Semaphore(concurrency)."""
    semaphore = asyncio.Semaphore(concurrency)
    latencies_ms: list[float] = []
    status_counts: Counter[int] = Counter()

    async def _worker(req_idx: int) -> None:
        async with semaphore:
            t0 = time.perf_counter()
            status_code = await request_fn(req_idx)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(elapsed_ms)
            status_counts[status_code] += 1

    start_all = time.perf_counter()
    await asyncio.gather(*[_worker(i) for i in range(total_requests)])
    duration = max(time.perf_counter() - start_all, 0.0001)

    latencies_ms.sort()
    ok_count = sum(cnt for code, cnt in status_counts.items() if 200 <= code < 400)
    return StageMetrics(
        stage_name=stage_name,
        concurrency=concurrency,
        total_requests=total_requests,
        duration_seconds=round(duration, 3),
        rps=round(total_requests / duration, 2),
        success_rate_percent=round((ok_count / total_requests) * 100.0, 2),
        p50_ms=_percentile(latencies_ms, 50.0),
        p95_ms=_percentile(latencies_ms, 95.0),
        p99_ms=_percentile(latencies_ms, 99.0),
        status_counts=dict(sorted(status_counts.items())),
    )


async def run_load_suite(
    *,
    base_url: str | None = None,
    warmup_requests: int = 30,
    steady_requests: int = 160,
    stress_requests: int = 300,
) -> LoadSuiteReport:
    """Run Ready, Steady, Stress, optimistic-lock contention, and rate-limit tests."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        settings = Settings(
            environment="load_test",
            log_level="WARNING",
            database_url_override=f"sqlite+aiosqlite:///{tmp_path / 'load.db'}",
            storage_local_path=tmp_path / "uploads",
            auth_enabled=False,
            rate_limit_enabled=True,
            rate_limit_requests_per_minute=2000,
            redis_cache_ttl_seconds=60,
        )
        engine = create_async_engine_from_url(settings.database_url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = create_session_factory(engine)
        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        dispatcher = FakeJobDispatcher()

        app = create_app(
            settings=settings,
            session_factory_override=session_factory,
            redis_override=fake_redis,
        )
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_dispatcher] = lambda: dispatcher
        app.dependency_overrides[get_embedding_provider] = lambda: DeterministicHashEmbeddingClient(
            768
        )

        seed_pdf = make_digital_pdf_bytes(
            "INVOICE INV-2026-1002\nDate: 2026-11-18\nSupplier: Delta Office Supplies Co.\n"
            "Subtotal: 500.00\nTax: 50.00\nTotal: 580.00"
        )
        dup_pdf = make_digital_pdf_bytes(
            "DUPLICATE BURST\nInvoice Number: INV-DUP-99\nTotal: 250.00 USD"
        )

        try:
            async with app.router.lifespan_context(app):
                client_ctx = (
                    AsyncClient(base_url=base_url, timeout=30.0)
                    if base_url
                    else AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
                )
                async with client_ctx as client:
                    # Seed 1 document and extract it for search/detail/PATCH contention
                    seed_up = (
                        await client.post(
                            "/api/v1/documents/upload",
                            files={"files": ("seed.pdf", seed_pdf, "application/pdf")},
                        )
                    ).json()[0]
                    seed_doc_id = uuid.UUID(seed_up["document_id"])
                    seed_job_id = uuid.UUID(seed_up["job_id"])
                    await execute_document_job_async(
                        document_id=seed_doc_id,
                        job_id=seed_job_id,
                        session_factory=session_factory,
                        redis=fake_redis,
                        settings=settings,
                        llm_client=MockInvoiceLLMClient(),
                        embedding_provider=DeterministicHashEmbeddingClient(768),
                    )
                    detail_data = (await client.get(f"/api/v1/documents/{seed_doc_id}")).json()
                    ext_id = detail_data["extractions"][0]["id"]

                    # Stage 1: Ready (Warmup)
                    async def _warmup_op(idx: int) -> int:
                        ep = (
                            "/api/v1/health/live",
                            "/api/v1/documents",
                            "/api/v1/search?q=Delta&mode=hybrid",
                        )[idx % 3]
                        return (await client.get(ep)).status_code

                    s1 = await _run_concurrent_stage(
                        stage_name="1_ready_warmup",
                        total_requests=warmup_requests,
                        concurrency=5,
                        request_fn=_warmup_op,
                    )

                    # Stage 2: Steady (Mixed Concurrent Reads + Unique & Duplicate Uploads)
                    async def _steady_op(idx: int) -> int:
                        mod = idx % 5
                        if mod == 0:
                            unique_pdf = make_digital_pdf_bytes(
                                f"STEADY INV-{idx}\nSupplier: Steady Vendor\nTotal: {100 + idx}.00"
                            )
                            resp = await client.post(
                                "/api/v1/documents/upload",
                                files={"files": (f"s_{idx}.pdf", unique_pdf, "application/pdf")},
                            )
                            return resp.status_code
                        if mod == 1:
                            resp = await client.post(
                                "/api/v1/documents/upload",
                                files={"files": ("dup.pdf", dup_pdf, "application/pdf")},
                            )
                            return resp.status_code
                        if mod == 2:
                            return (
                                await client.get(f"/api/v1/documents/{seed_doc_id}")
                            ).status_code
                        if mod == 3:
                            return (
                                await client.post(
                                    "/api/v1/search",
                                    json={"query": "Delta Office", "mode": "hybrid"},
                                )
                            ).status_code
                        return (await client.get("/api/v1/metrics/summary")).status_code

                    s2 = await _run_concurrent_stage(
                        stage_name="2_steady_mixed_rw",
                        total_requests=steady_requests,
                        concurrency=20,
                        request_fn=_steady_op,
                    )

                    # Stage 3: Concurrent Optimistic Lock Contention (20 simultaneous PATCHes on v1)
                    async def _patch_op(idx: int) -> int:
                        resp = await client.patch(
                            f"/api/v1/extractions/{ext_id}",
                            json={
                                "expected_version": 1,
                                "total": f"{550 + idx}.00",
                                "reconcile_after_save": False,
                            },
                        )
                        return resp.status_code

                    patch_statuses = await asyncio.gather(*[_patch_op(i) for i in range(20)])
                    patch_counts = Counter(patch_statuses)
                    after_detail = (await client.get(f"/api/v1/documents/{seed_doc_id}")).json()
                    contention = ContentionMetrics(
                        total_concurrent_patches=20,
                        succeeded_200=patch_counts.get(200, 0),
                        conflicts_409=patch_counts.get(409, 0),
                        other_statuses={
                            k: v for k, v in patch_counts.items() if k not in (200, 409)
                        },
                        final_version=after_detail["extractions"][0]["version"],
                    )

                    # Stage 4: Stress Burst (high concurrency reads + search + health)
                    async def _stress_op(idx: int) -> int:
                        mod = idx % 4
                        if mod == 0:
                            return (await client.get("/api/v1/health")).status_code
                        if mod == 1:
                            return (await client.get("/api/v1/documents?limit=20")).status_code
                        if mod == 2:
                            return (
                                await client.get(f"/api/v1/documents/{seed_doc_id}/status")
                            ).status_code
                        return (
                            await client.post(
                                "/api/v1/search",
                                json={"query": "Delta", "mode": "hybrid"},
                            )
                        ).status_code

                    s3 = await _run_concurrent_stage(
                        stage_name="3_stress_burst",
                        total_requests=stress_requests,
                        concurrency=50,
                        request_fn=_stress_op,
                    )

            # Stage 5: Tight Rate-Limit Stress Check (limit=25/min, burst=40 -> expect 429s)
            rl_count = await _measure_rate_limit_burst(
                tmp_path=tmp_path,
                session_factory=session_factory,
                limit_per_minute=25,
                burst_requests=40,
            )

            return LoadSuiteReport(
                stages=[s1, s2, s3],
                optimistic_lock_contention=contention,
                rate_limit_429_triggered=rl_count,
            )
        finally:
            await close_redis_client(fake_redis)
            await engine.dispose()


async def _measure_rate_limit_burst(
    *,
    tmp_path: Path,
    session_factory: Any,
    limit_per_minute: int,
    burst_requests: int,
) -> int:
    """Fire burst_requests against a tightly rate-limited app and return 429 count."""
    tight_settings = Settings(
        environment="rate_limit_test",
        log_level="WARNING",
        database_url_override=f"sqlite+aiosqlite:///{tmp_path / 'load.db'}",
        storage_local_path=tmp_path / "uploads",
        auth_enabled=False,
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=limit_per_minute,
    )
    rl_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=tight_settings,
        session_factory_override=session_factory,
        redis_override=rl_redis,
    )
    app.dependency_overrides[get_settings] = lambda: tight_settings
    app.dependency_overrides[get_dispatcher] = lambda: FakeJobDispatcher()
    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            statuses = await asyncio.gather(
                *[(client.get("/api/v1/documents")) for _ in range(burst_requests)]
            )
            return sum(1 for resp in statuses if resp.status_code == 429)
    finally:
        await close_redis_client(rl_redis)


def _format_report(report: LoadSuiteReport) -> str:
    """Format LoadSuiteReport as readable text without print()."""
    lines = ["=== READY, STEADY, STRESS LOAD TEST REPORT ==="]
    for stage in report.stages:
        lines.append(
            f"[{stage.stage_name}] c={stage.concurrency} | reqs={stage.total_requests} "
            f"| dur={stage.duration_seconds}s | rps={stage.rps} | ok={stage.success_rate_percent}% "
            f"| p50={stage.p50_ms}ms | p95={stage.p95_ms}ms | p99={stage.p99_ms}ms "
            f"| statuses={stage.status_counts}"
        )
    c = report.optimistic_lock_contention
    lines.append(
        f"[optimistic_lock_contention] concurrent={c.total_concurrent_patches} "
        f"| 200_OK={c.succeeded_200} | 409_CONFLICT={c.conflicts_409} "
        f"| other={c.other_statuses} | final_version={c.final_version}"
    )
    lines.append(
        f"[rate_limit_burst] 429_triggered={report.rate_limit_429_triggered}/40 (limit=25)"
    )
    return "\n".join(lines)


def main() -> int:
    """CLI entrypoint for standalone Ready-Steady-Stress execution."""
    parser = argparse.ArgumentParser(description="Run Ready-Steady-Stress load tests.")
    parser.add_argument("--base-url", default=None, help="Optional live server base URL.")
    parser.add_argument("--warmup", type=int, default=30)
    parser.add_argument("--steady", type=int, default=160)
    parser.add_argument("--stress", type=int, default=300)
    args = parser.parse_args()

    report = asyncio.run(
        run_load_suite(
            base_url=args.base_url,
            warmup_requests=args.warmup,
            steady_requests=args.steady,
            stress_requests=args.stress,
        )
    )
    sys.stdout.write(f"{_format_report(report)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
