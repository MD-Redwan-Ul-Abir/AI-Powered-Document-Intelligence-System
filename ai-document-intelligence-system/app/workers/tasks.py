"""Idempotent Celery background tasks with Redis locking, retries, and progress."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING, Any

from ai_engine.extractor import TransientExtractionError, TransientLLMError
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, correlation_id_var
from app.core.redis import (
    DistributedLockError,
    RedisClient,
    close_redis_client,
    create_redis_client,
    distributed_lock,
)
from app.db.models import JobStatus
from app.db.session import create_async_engine_from_settings, create_session_factory
from app.repositories.exceptions import RecordNotFoundError
from app.repositories.job_repo import JobRepository
from app.services.llm_clients import build_embedding_provider, build_llm_client
from app.services.pipeline_runner import PipelineRunner
from app.services.review_service import ReconciliationService
from app.services.storage import LocalStorageBackend
from app.workers.celery_app import celery_app

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)


async def execute_document_job_async(
    *,
    document_id: uuid.UUID,
    job_id: uuid.UUID,
    session_factory: async_sessionmaker[AsyncSession],
    redis: RedisClient,
    settings: Settings,
    llm_client: Any = None,
    embedding_provider: Any = None,
) -> str:
    """Acquire distributed lock and run PipelineRunner idempotently."""
    lock_key = f"lock:doc:{document_id}"
    try:
        async with (
            distributed_lock(
                redis,
                lock_key,
                ttl_seconds=settings.redis_lock_ttl_seconds,
                auto_renew=True,
            ),
            session_factory() as session,
        ):
            job = await JobRepository(session).get_by_id(job_id)
            if job is not None and job.status == JobStatus.COMPLETED.value:
                logger.info(
                    "Skipping already completed job",
                    extra={"document_id": str(document_id), "job_id": str(job_id)},
                )
                return "already_completed"

            runner = PipelineRunner(
                session=session,
                storage=LocalStorageBackend(settings.storage_local_path),
                settings=settings,
                llm_client=llm_client or build_llm_client(settings),
                embedding_provider=embedding_provider or build_embedding_provider(settings),
                redis=redis,
            )
            try:
                status = await runner.process_document(document_id=document_id, job_id=job_id)
                return status.value
            except RecordNotFoundError:
                logger.info(
                    "Skipping job for deleted or missing document",
                    extra={"document_id": str(document_id), "job_id": str(job_id)},
                )
                return "deleted_skipped"
    except DistributedLockError:
        logger.warning(
            "Skipped duplicate task delivery; distributed lock active",
            extra={"document_id": str(document_id), "job_id": str(job_id)},
        )
        return "locked_skipped"


async def _run_document_task_entrypoint(document_id: str, job_id: str) -> str:
    """Initialize worker DB/Redis resources and execute document job cleanly."""
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_async_engine_from_settings(settings)
    session_factory = create_session_factory(engine)
    redis = create_redis_client(settings)
    try:
        return await execute_document_job_async(
            document_id=uuid.UUID(document_id),
            job_id=uuid.UUID(job_id),
            session_factory=session_factory,
            redis=redis,
            settings=settings,
        )
    finally:
        await close_redis_client(redis)
        await engine.dispose()


async def _run_reconcile_task_entrypoint(document_ids: list[str] | None) -> str:
    """Initialize worker DB/Redis resources and execute cross-verification run."""
    settings = get_settings()
    engine = create_async_engine_from_settings(settings)
    session_factory = create_session_factory(engine)
    redis = create_redis_client(settings)
    try:
        async with session_factory() as session:
            service = ReconciliationService(session=session, redis=redis)
            parsed_ids = [uuid.UUID(val) for val in document_ids] if document_ids else None
            result = await service.run_reconciliation(
                document_ids=parsed_ids,
                include_pdf_to_pdf=True,
                include_pdf_to_spreadsheet=True,
                actor="celery_worker",
            )
            return str(result.run_id)
    finally:
        await close_redis_client(redis)
        await engine.dispose()


@celery_app.task(  # type: ignore[untyped-decorator]
    bind=True,
    name="app.workers.tasks.process_document_task",
    max_retries=5,
    autoretry_for=(TransientLLMError, TransientExtractionError, TimeoutError, ConnectionError),
    retry_backoff=True,
    retry_backoff_max=60,
    retry_jitter=True,
)
def process_document_task(self: Any, *, document_id: str, job_id: str) -> str:
    """Celery task orchestrating asynchronous document parsing, extraction, and validation."""
    token = correlation_id_var.set(str(getattr(self.request, "id", "") or job_id))
    try:
        return asyncio.run(_run_document_task_entrypoint(document_id, job_id))
    finally:
        correlation_id_var.reset(token)


@celery_app.task(  # type: ignore[untyped-decorator]
    bind=True,
    name="app.workers.tasks.reconcile_documents_task",
    max_retries=3,
    autoretry_for=(TimeoutError, ConnectionError),
    retry_backoff=True,
    retry_jitter=True,
)
def reconcile_documents_task(self: Any, *, document_ids: list[str] | None = None) -> str:
    """Celery task executing cross-document reconciliation asynchronously."""
    token = correlation_id_var.set(str(getattr(self.request, "id", "") or "reconcile"))
    try:
        return asyncio.run(_run_reconcile_task_entrypoint(document_ids))
    finally:
        correlation_id_var.reset(token)
