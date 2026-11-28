"""Celery application configuration with Redis broker and dual-queue routing."""

from __future__ import annotations

from typing import TYPE_CHECKING

from celery import Celery  # type: ignore[import-untyped]
from kombu import Queue  # type: ignore[attr-defined]

from app.core.config import Settings, get_settings

if TYPE_CHECKING:
    from app.services.ingestion_service import JobDispatcher


def create_celery_app(settings: Settings | None = None) -> Celery:
    """Configure Celery app with Redis broker/backend and priority queues."""
    cfg = settings or get_settings()
    app = Celery(
        "doc_intelligence",
        broker=cfg.celery_broker_url,
        backend=cfg.celery_result_backend,
        include=["app.workers.tasks"],
    )
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        timezone="UTC",
        enable_utc=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_default_queue="high_priority",
        task_queues=(
            Queue("high_priority", routing_key="high_priority"),  # type: ignore[no-untyped-call]
            Queue("heavy_pdf", routing_key="heavy_pdf"),  # type: ignore[no-untyped-call]
        ),
        task_routes={
            "app.workers.tasks.process_document_task": {"queue": "high_priority"},
            "app.workers.tasks.reconcile_documents_task": {"queue": "high_priority"},
        },
        broker_connection_retry_on_startup=True,
    )
    return app


celery_app: Celery = create_celery_app()


class CeleryJobDispatcher:
    """Dispatches document jobs onto Celery Redis queues."""

    def __init__(self, app: Celery | None = None) -> None:
        """Bind dispatcher to a Celery instance."""
        self._app = app or celery_app

    def dispatch_document(
        self,
        *,
        document_id: str,
        job_id: str,
        queue_name: str,
    ) -> str:
        """Enqueue process_document_task to the requested queue and return task ID."""
        async_result = self._app.send_task(
            "app.workers.tasks.process_document_task",
            kwargs={"document_id": document_id, "job_id": job_id},
            queue=queue_name,
        )
        return str(async_result.id)


def get_job_dispatcher() -> JobDispatcher:
    """Provide default CeleryJobDispatcher instance."""
    return CeleryJobDispatcher()
