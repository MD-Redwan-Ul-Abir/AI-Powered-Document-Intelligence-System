"""End-to-end live verification script for FastAPI, workers, DB, pipeline, and AI engine."""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fakeredis.aioredis
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import get_dispatcher, get_embedding_provider
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client
from app.db.base import Base
from app.db.session import create_async_engine_from_url, create_session_factory
from app.main import create_app
from app.services.llm_clients import build_embedding_provider, build_llm_client
from app.workers.tasks import execute_document_job_async

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_MANUAL_FILES_DIR = _PROJECT_ROOT / "manual_test_files"
_VALID_TEST_FILES: tuple[tuple[str, str], ...] = (
    ("sample_invoices.pdf", "application/pdf"),
    ("scanned_receipt_tilted.png", "image/png"),
    (
        "accounting_ledger.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    ("vendor_export_semicolon.csv", "text/csv"),
)


def _emit(line: str = "") -> None:
    """Write output cleanly to stdout without using print()."""
    sys.stdout.write(f"{line}\n")


def _banner(title: str) -> None:
    """Print a section header."""
    bar = "=" * 72
    _emit(f"\n{bar}\n{title}\n{bar}")


class AsyncInlineJobDispatcher:
    """In-process dispatcher launching real execute_document_job_async tasks (no Docker)."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        redis: fakeredis.aioredis.FakeRedis,
        settings: Settings,
    ) -> None:
        """Store references needed to launch background asyncio pipeline tasks."""
        self._session_factory = session_factory
        self._redis = redis
        self._settings = settings
        self.tasks: set[asyncio.Task[str]] = set()

    def dispatch_document(
        self,
        *,
        document_id: str,
        job_id: str,
        queue_name: str,
    ) -> str:
        """Schedule background PipelineRunner execution via asyncio task."""
        task_id = f"local-{uuid.uuid4().hex[:12]}"
        task = asyncio.create_task(
            execute_document_job_async(
                document_id=uuid.UUID(document_id),
                job_id=uuid.UUID(job_id),
                session_factory=self._session_factory,
                redis=self._redis,
                settings=self._settings,
            )
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task_id


@asynccontextmanager
async def _open_client(
    *,
    base_url: str | None,
    api_key: str | None,
) -> AsyncIterator[tuple[AsyncClient, str]]:
    """Yield an AsyncClient pointing to either a live HTTP server or local in-process app."""
    headers: dict[str, str] = {}
    if api_key:
        headers["X-API-Key"] = api_key

    if base_url:
        async with AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
            yield client, "remote"
        return

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        base_settings = get_settings()
        local_settings = base_settings.model_copy(
            update={
                "environment": "local_e2e",
                "log_level": "WARNING",
                "database_url_override": f"sqlite+aiosqlite:///{tmp_path / 'local_e2e.db'}",
                "storage_local_path": tmp_path / "uploads",
                "auth_enabled": False,
                "rate_limit_enabled": False,
            }
        )
        engine = create_async_engine_from_url(local_settings.database_url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = create_session_factory(engine)
        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        dispatcher = AsyncInlineJobDispatcher(
            session_factory=session_factory,
            redis=fake_redis,
            settings=local_settings,
        )

        app = create_app(
            settings=local_settings,
            session_factory_override=session_factory,
            redis_override=fake_redis,
        )
        app.dependency_overrides[get_settings] = lambda: local_settings
        app.dependency_overrides[get_dispatcher] = lambda: dispatcher
        app.dependency_overrides[get_embedding_provider] = lambda: build_embedding_provider(
            local_settings
        )

        llm_configured = build_llm_client(local_settings) is not None
        _emit(
            "[MODE] Local no-Docker mode (SQLite + FakeRedis + inline async worker) | "
            f"live_llm_key_present={llm_configured} | model={local_settings.llm_model_name}"
        )

        try:
            async with (
                app.router.lifespan_context(app),
                AsyncClient(
                    transport=ASGITransport(app=app),
                    base_url="http://local-app",
                    headers=headers,
                    timeout=60.0,
                ) as client,
            ):
                yield client, "local"
                if dispatcher.tasks:
                    await asyncio.gather(*list(dispatcher.tasks), return_exceptions=True)
        finally:
            await close_redis_client(fake_redis)
            await engine.dispose()


async def _check_health(client: AsyncClient, mode: str) -> None:
    """Step 1: Check health and dependency readiness."""
    _banner("1. HEALTH & READINESS CHECK")
    include_workers = "true" if mode == "remote" else "false"
    resp = await client.get(f"/api/v1/health?include_workers={include_workers}")
    _emit(f"GET /api/v1/health -> HTTP {resp.status_code}")
    _emit(f"  Payload: {resp.json()}")
    if resp.status_code != 200:
        raise RuntimeError(f"Health probe failed: {resp.status_code} {resp.text}")


async def _upload_manual_files(client: AsyncClient) -> list[dict[str, Any]]:
    """Step 2: Upload corrupted file (expect 400) and all valid manual_test_files."""
    _banner("2. UPLOAD & CORRUPTED FILE GUARD")
    corrupted_path = _MANUAL_FILES_DIR / "corrupted_fake.pdf"
    if corrupted_path.is_file():
        bad_resp = await client.post(
            "/api/v1/documents/upload",
            files={"files": ("corrupted_fake.pdf", corrupted_path.read_bytes(), "application/pdf")},
        )
        _emit(
            f"POST /upload (corrupted_fake.pdf) -> HTTP {bad_resp.status_code} "
            f"| body={bad_resp.json()}"
        )
        if bad_resp.status_code != 400:
            raise RuntimeError(f"Expected 400 for corrupted_fake.pdf, got {bad_resp.status_code}")

    uploaded_items: list[dict[str, Any]] = []
    for filename, mime_type in _VALID_TEST_FILES:
        file_path = _MANUAL_FILES_DIR / filename
        if not file_path.is_file():
            raise FileNotFoundError(f"Missing manual test file: {file_path}")
        resp = await client.post(
            "/api/v1/documents/upload",
            files={"files": (filename, file_path.read_bytes(), mime_type)},
        )
        if resp.status_code != 202:
            raise RuntimeError(f"Upload failed for {filename}: {resp.status_code} {resp.text}")
        item: dict[str, Any] = resp.json()[0]
        uploaded_items.append(item)
        _emit(
            f"POST /upload ({filename}) -> doc_id={item['document_id']} "
            f"| job_id={item['job_id']} | queue={item['queue_name']} "
            f"| dedup={item['deduplicated']}"
        )
    return uploaded_items


async def _poll_until_finished(
    client: AsyncClient,
    uploaded_items: list[dict[str, Any]],
    *,
    timeout_seconds: float,
) -> None:
    """Step 3: Poll /documents/{id}/status until all jobs reach terminal state."""
    _banner("3. POLLING BACKGROUND PROCESSING JOBS")
    deadline = time.monotonic() + timeout_seconds
    pending = {item["document_id"]: item["filename"] for item in uploaded_items}

    while pending and time.monotonic() < deadline:
        for doc_id in list(pending):
            resp = await client.get(f"/api/v1/documents/{doc_id}/status")
            if resp.status_code != 200:
                raise RuntimeError(f"Status poll failed for {doc_id}: {resp.status_code}")
            job = resp.json()
            if job["status"] in ("completed", "failed", "cancelled"):
                name = pending.pop(doc_id)
                _emit(
                    f"  Finished: {name} | job_status={job['status']} "
                    f"| progress={job['progress_percent']}% | stage={job['current_stage']}"
                )
                if job["error_message"]:
                    _emit(f"    error={job['error_message']}")
        if pending:
            await asyncio.sleep(0.5)

    if pending:
        raise TimeoutError(f"Timed out waiting for documents: {list(pending.values())}")


async def _verify_extractions_and_correction(
    client: AsyncClient,
    uploaded_items: list[dict[str, Any]],
) -> None:
    """Step 4a: Inspect extracted records, validation flags, PATCH correction & 409 lock."""
    _banner("4. EXTRACTIONS, VALIDATION & OPTIMISTIC-LOCK CORRECTION")
    pdf_doc_id = uploaded_items[0]["document_id"]
    detail = (await client.get(f"/api/v1/documents/{pdf_doc_id}")).json()
    _emit(
        f"PDF Detail ({detail['filename']}): status={detail['status']} "
        f"| pages={detail['page_count']} | extractions={len(detail['extractions'])}"
    )

    all_exts = (await client.get("/api/v1/extractions?limit=50")).json()
    _emit(f"GET /api/v1/extractions -> total={all_exts['total']}")

    target_to_fix: dict[str, Any] | None = None
    for ext in all_exts["items"]:
        _emit(
            f"  - inv={ext['invoice_number']!r} | supplier={ext['supplier_name']!r} "
            f"| total={ext['total']!r} | valid={ext['is_valid']} "
            f"| review={ext['needs_manual_review']} | ver={ext['version']}"
        )
        for issue in ext["validation_issues"]:
            _emit(f"      * [{issue['severity']}] {issue['rule_code']}: {issue['message']}")
        if ext["invoice_number"] == "INV-2026-1002" and not ext["is_valid"]:
            target_to_fix = ext

    if target_to_fix is not None:
        ext_id = target_to_fix["id"]
        ver = target_to_fix["version"]
        patch_ok = await client.patch(
            f"/api/v1/extractions/{ext_id}",
            json={
                "expected_version": ver,
                "total": "550.00",
                "customer_name": "Care Guide Operational Support",
                "resolution_note": "Manual verification test fix",
                "reconcile_after_save": False,
            },
        )
        _emit(
            f"PATCH /extractions/{ext_id} (v={ver}) -> HTTP {patch_ok.status_code} "
            f"| new_total={patch_ok.json()['total']} | valid={patch_ok.json()['is_valid']} "
            f"| new_ver={patch_ok.json()['version']}"
        )
        stale_patch = await client.patch(
            f"/api/v1/extractions/{ext_id}",
            json={"expected_version": ver, "total": "999.00", "reconcile_after_save": False},
        )
        _emit(
            f"PATCH /extractions/{ext_id} (stale v={ver}) -> HTTP {stale_patch.status_code} "
            f"| error_code={stale_patch.json().get('error_code')}"
        )
        history = (await client.get(f"/api/v1/extractions/{ext_id}/history")).json()
        _emit(f"GET /extractions/{ext_id}/history -> {len(history)} audit entry(ies)")


async def _verify_reconciliation_and_search(client: AsyncClient) -> None:
    """Step 4b: Execute cross-verification and test hybrid search + metrics summary."""
    _banner("5. CROSS-VERIFICATION & HYBRID SEARCH")
    recon_run = await client.post(
        "/api/v1/reconciliation/run",
        json={"include_pdf_to_pdf": True, "include_pdf_to_spreadsheet": True},
    )
    run_data = recon_run.json()
    _emit(
        f"POST /reconciliation/run -> HTTP {recon_run.status_code} "
        f"| checked={run_data['total_checked']} | matched={run_data['matched_count']} "
        f"| discrepancies={run_data['discrepancy_count']}"
    )
    for item in run_data["items"]:
        _emit(
            f"  - [{item['status']}] type={item['verification_type']} "
            f"| provenance={item['target_provenance']} | review={item['needs_manual_review']}"
        )

    recon_list = (await client.get("/api/v1/reconciliation?limit=20")).json()
    _emit(f"GET /api/v1/reconciliation -> total={recon_list['total']}")

    s1 = (await client.get("/api/v1/search?q=Acme+Cloud&mode=hybrid")).json()
    s2 = (await client.get("/api/v1/search?q=Acme+Cloud&mode=hybrid")).json()
    _emit(
        f"GET /api/v1/search -> total={s1['total']} "
        f"| cache_hit_1={s1['cache_hit']} | cache_hit_2={s2['cache_hit']}"
    )
    for hit in s1["items"][:3]:
        _emit(
            f"  - {hit['filename']} | inv={hit['invoice_number']!r} | score={hit['combined_score']}"
        )

    metrics = (await client.get("/api/v1/metrics/summary")).json()
    _emit(f"GET /api/v1/metrics/summary -> {metrics}")


async def run_verification(
    *,
    base_url: str | None,
    api_key: str | None,
    timeout_seconds: float,
) -> int:
    """Execute the full live verification workflow."""
    async with _open_client(base_url=base_url, api_key=api_key) as (client, mode):
        await _check_health(client, mode)
        uploaded = await _upload_manual_files(client)
        await _poll_until_finished(client, uploaded, timeout_seconds=timeout_seconds)
        await _verify_extractions_and_correction(client, uploaded)
        await _verify_reconciliation_and_search(client)
    _emit("\nLive end-to-end backend verification COMPLETED.")
    return 0


def main() -> int:
    """CLI entrypoint supporting both Docker (--base-url) and local no-Docker runs."""
    parser = argparse.ArgumentParser(
        description="Verify live FastAPI + Workers + DB + Pipeline + AI Engine integration."
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Target running API base URL (e.g. http://localhost:8000). Omit for local mode.",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Optional X-API-Key header if AUTH_ENABLED=true.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Maximum seconds to wait for background jobs to finish.",
    )
    args = parser.parse_args()
    return asyncio.run(
        run_verification(
            base_url=args.base_url,
            api_key=args.api_key,
            timeout_seconds=args.timeout,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
