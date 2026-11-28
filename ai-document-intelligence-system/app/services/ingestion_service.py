"""Streaming file ingestion, scoped SHA-256 deduplication, and background job dispatch."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING, Protocol

from app.core.redis import DistributedLockError, cache_delete_prefix, distributed_lock
from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import Document, DocumentStatus, JobStatus, ProcessingJob
from app.repositories.audit_repo import AuditLogRepository
from app.repositories.document_repo import DocumentRepository
from app.repositories.exceptions import DuplicateRecordError, RecordNotFoundError
from app.repositories.job_repo import JobRepository
from app.schemas.api_responses import DocumentUploadResponse, JobStatusResponse
from document_pipeline.exceptions import DocumentProcessingError
from document_pipeline.ingestion_guard import (
    DocumentFormat,
    IngestedFileMetadata,
    validate_ingested_file,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import Settings
    from app.core.redis import RedisClient
    from app.services.storage import StorageBackend, StoredObjectMetadata

logger = logging.getLogger(__name__)

QUEUE_HIGH_PRIORITY = "high_priority"
QUEUE_HEAVY_PDF = "heavy_pdf"


class JobDispatcher(Protocol):
    """Interface for enqueueing asynchronous document processing jobs."""

    def dispatch_document(
        self,
        *,
        document_id: str,
        job_id: str,
        queue_name: str,
    ) -> str:
        """Enqueue processing task and return broker task ID."""


class IngestionService:
    """Coordinates streaming upload, validation, scoped deduplication, and job enqueueing."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        storage: StorageBackend,
        dispatcher: JobDispatcher,
        settings: Settings,
        redis: RedisClient | None = None,
    ) -> None:
        """Inject database session, storage backend, job dispatcher, and settings."""
        self._session = session
        self._storage = storage
        self._dispatcher = dispatcher
        self._settings = settings
        self._redis = redis
        self._doc_repo = DocumentRepository(session)
        self._job_repo = JobRepository(session)
        self._audit_repo = AuditLogRepository(session)

    def select_queue(self, *, detected_format: DocumentFormat, size_bytes: int) -> str:
        """Route large PDFs to the heavy_pdf queue and other documents to high_priority."""
        if (
            detected_format == DocumentFormat.PDF
            and size_bytes >= self._settings.heavy_pdf_size_threshold_bytes
        ):
            return QUEUE_HEAVY_PDF
        return QUEUE_HIGH_PRIORITY

    async def ingest_batch(
        self,
        *,
        uploads: Sequence[tuple[str, AsyncIterator[bytes]]],
        actor: str = "api",
        scope: AccessScope | None = None,
    ) -> list[DocumentUploadResponse]:
        """Stream and validate a batch atomically, rolling back staged files on any failure."""
        if not uploads:
            raise DocumentProcessingError("At least one upload file must be provided.")
        if len(uploads) > self._settings.max_upload_batch_files:
            raise DocumentProcessingError(
                f"Upload batch size {len(uploads)} exceeds maximum allowed "
                f"({self._settings.max_upload_batch_files} files)."
            )

        eff_scope = scope or build_unrestricted_scope()
        staged: list[tuple[uuid.UUID, str, StoredObjectMetadata, IngestedFileMetadata]] = []
        pending_dispatch: list[tuple[uuid.UUID, uuid.UUID, str]] = []
        try:
            for filename, stream in uploads:
                document_id = uuid.uuid4()
                stored = await self._storage.save_stream(
                    str(document_id),
                    filename,
                    stream,
                    max_bytes=self._settings.max_file_size_bytes,
                )
                try:
                    meta = await asyncio.to_thread(
                        validate_ingested_file,
                        stored.resolved_path,
                        self._settings.max_file_size_bytes,
                    )
                except Exception:
                    await self._storage.delete(stored.storage_key)
                    raise
                staged.append((document_id, filename, stored, meta))

            responses: list[DocumentUploadResponse] = []
            seen_in_batch: dict[str, DocumentUploadResponse] = {}
            committed_storage_keys: list[str] = []

            for document_id, orig_filename, stored, meta in staged:
                if meta.sha256_hash in seen_in_batch:
                    await self._storage.delete(stored.storage_key)
                    dup_resp = seen_in_batch[meta.sha256_hash].model_copy(
                        update={"deduplicated": True}
                    )
                    responses.append(dup_resp)
                    continue

                existing = await self._find_or_wait_existing(
                    meta.sha256_hash,
                    scope=eff_scope,
                    wait_if_locked=False,
                )
                if existing is not None:
                    await self._storage.delete(stored.storage_key)
                    dup_resp = await self._deduplicated_response(existing, scope=eff_scope)
                    seen_in_batch[meta.sha256_hash] = dup_resp
                    responses.append(dup_resp)
                    continue

                queue_name = self.select_queue(
                    detected_format=meta.detected_format,
                    size_bytes=meta.file_size_bytes,
                )
                document = Document(
                    id=document_id,
                    owner_id=eff_scope.actor_user_id,
                    tenant_id=eff_scope.tenant_id,
                    filename=stored.resolved_path.name,
                    original_filename=orig_filename,
                    mime_type=meta.mime_type,
                    detected_format=meta.detected_format.value,
                    file_size_bytes=meta.file_size_bytes,
                    sha256_hash=meta.sha256_hash,
                    storage_key=stored.storage_key,
                    status=DocumentStatus.QUEUED.value,
                )
                created_doc, job = await self._persist_with_dedup_lock(
                    document=document,
                    queue_name=queue_name,
                    actor=actor,
                    storage_key=stored.storage_key,
                    scope=eff_scope,
                )
                if created_doc is None or job is None:
                    existing_winner = await self._find_or_wait_existing(
                        meta.sha256_hash,
                        scope=eff_scope,
                        wait_if_locked=True,
                    )
                    if existing_winner is None:
                        raise DuplicateRecordError(
                            f"Concurrent upload conflict for sha256 '{meta.sha256_hash}'."
                        )
                    dup_resp = await self._deduplicated_response(existing_winner, scope=eff_scope)
                    seen_in_batch[meta.sha256_hash] = dup_resp
                    responses.append(dup_resp)
                    continue

                committed_storage_keys.append(stored.storage_key)
                pending_dispatch.append((created_doc.id, job.id, queue_name))
                upload_resp = DocumentUploadResponse(
                    document_id=created_doc.id,
                    job_id=job.id,
                    filename=created_doc.filename,
                    sha256_hash=created_doc.sha256_hash,
                    detected_format=created_doc.detected_format,
                    file_size_bytes=created_doc.file_size_bytes,
                    status=created_doc.status,
                    queue_name=queue_name,
                    deduplicated=False,
                )
                seen_in_batch[meta.sha256_hash] = upload_resp
                responses.append(upload_resp)

            for doc_id, job_id, queue_name in pending_dispatch:
                task_id = self._dispatcher.dispatch_document(
                    document_id=str(doc_id),
                    job_id=str(job_id),
                    queue_name=queue_name,
                )
                await self._job_repo.set_celery_task_id(job_id, task_id)
            if pending_dispatch:
                await self._session.commit()
                if self._redis is not None:
                    await cache_delete_prefix(self._redis, "docs:list:")

            return responses
        except Exception:
            await self._session.rollback()
            for doc_id, _job_id, _queue_name in pending_dispatch:
                stale_doc = await self._doc_repo.get_by_id(doc_id)
                if stale_doc is not None:
                    await self._doc_repo.soft_delete_by_id(doc_id, actor=actor)
            if pending_dispatch:
                await self._session.commit()
            for _, _, stored, _ in staged:
                await self._storage.delete(stored.storage_key)
            raise

    async def ingest_stream(
        self,
        *,
        filename: str,
        stream: AsyncIterator[bytes],
        actor: str = "api",
        scope: AccessScope | None = None,
    ) -> DocumentUploadResponse:
        """Stream upload to disk, validate magic bytes, deduplicate per scope, and enqueue."""
        eff_scope = scope or build_unrestricted_scope()
        document_id = uuid.uuid4()
        stored = await self._storage.save_stream(
            str(document_id),
            filename,
            stream,
            max_bytes=self._settings.max_file_size_bytes,
        )

        try:
            meta = await asyncio.to_thread(
                validate_ingested_file,
                stored.resolved_path,
                self._settings.max_file_size_bytes,
            )
        except Exception:
            await self._storage.delete(stored.storage_key)
            raise

        existing = await self._find_or_wait_existing(
            meta.sha256_hash,
            scope=eff_scope,
            wait_if_locked=False,
        )
        if existing is not None:
            await self._storage.delete(stored.storage_key)
            return await self._deduplicated_response(existing, scope=eff_scope)

        queue_name = self.select_queue(
            detected_format=meta.detected_format,
            size_bytes=meta.file_size_bytes,
        )
        document = Document(
            id=document_id,
            owner_id=eff_scope.actor_user_id,
            tenant_id=eff_scope.tenant_id,
            filename=stored.resolved_path.name,
            original_filename=filename,
            mime_type=meta.mime_type,
            detected_format=meta.detected_format.value,
            file_size_bytes=meta.file_size_bytes,
            sha256_hash=meta.sha256_hash,
            storage_key=stored.storage_key,
            status=DocumentStatus.QUEUED.value,
        )

        created_doc, job = await self._persist_with_dedup_lock(
            document=document,
            queue_name=queue_name,
            actor=actor,
            storage_key=stored.storage_key,
            scope=eff_scope,
        )
        if created_doc is None or job is None:
            existing_winner = await self._find_or_wait_existing(
                meta.sha256_hash,
                scope=eff_scope,
                wait_if_locked=True,
            )
            if existing_winner is None:
                raise DuplicateRecordError(
                    f"Concurrent upload conflict for sha256 '{meta.sha256_hash}'."
                )
            return await self._deduplicated_response(existing_winner, scope=eff_scope)

        task_id = self._dispatcher.dispatch_document(
            document_id=str(created_doc.id),
            job_id=str(job.id),
            queue_name=queue_name,
        )
        await self._job_repo.set_celery_task_id(job.id, task_id)
        await self._session.commit()

        if self._redis is not None:
            await cache_delete_prefix(self._redis, "docs:list:")

        logger.info(
            "Ingested document and dispatched job",
            extra={
                "document_id": str(created_doc.id),
                "job_id": str(job.id),
                "queue_name": queue_name,
            },
        )
        return DocumentUploadResponse(
            document_id=created_doc.id,
            job_id=job.id,
            filename=created_doc.filename,
            sha256_hash=created_doc.sha256_hash,
            detected_format=created_doc.detected_format,
            file_size_bytes=created_doc.file_size_bytes,
            status=created_doc.status,
            queue_name=queue_name,
            deduplicated=False,
        )

    async def _deduplicated_response(
        self,
        existing: Document,
        *,
        scope: AccessScope,
    ) -> DocumentUploadResponse:
        """Build deduplicated upload response for an already-stored document in scope."""
        latest_job = await self._job_repo.get_latest_for_document(existing.id, scope=scope)
        return DocumentUploadResponse(
            document_id=existing.id,
            job_id=latest_job.id if latest_job else None,
            filename=existing.filename,
            sha256_hash=existing.sha256_hash,
            detected_format=existing.detected_format,
            file_size_bytes=existing.file_size_bytes,
            status=existing.status,
            queue_name=latest_job.queue_name if latest_job else None,
            deduplicated=True,
        )

    async def _find_or_wait_existing(
        self,
        sha256_hash: str,
        *,
        scope: AccessScope,
        wait_if_locked: bool,
    ) -> Document | None:
        """Look up existing scoped document, polling briefly if concurrent upload is committing."""
        attempts = 40 if wait_if_locked else 1
        for attempt in range(attempts):
            if wait_if_locked and self._session.in_transaction():
                await self._session.rollback()
            found = await self._doc_repo.get_by_sha256(sha256_hash, scope=scope)
            if found is not None:
                return found
            if attempt + 1 < attempts:
                await asyncio.sleep(0.05)
        return None

    async def _persist_with_dedup_lock(
        self,
        *,
        document: Document,
        queue_name: str,
        actor: str,
        storage_key: str,
        scope: AccessScope,
    ) -> tuple[Document | None, ProcessingJob | None]:
        """Serialize DB insertion per (scope, sha256_hash) using Redis lock when available."""

        async def _commit_new_record() -> tuple[Document | None, ProcessingJob | None]:
            already = await self._doc_repo.get_by_sha256(document.sha256_hash, scope=scope)
            if already is not None:
                await self._storage.delete(storage_key)
                return None, None
            try:
                await self._doc_repo.create(document)
            except DuplicateRecordError:
                await self._storage.delete(storage_key)
                return None, None

            new_job = await self._job_repo.create(
                ProcessingJob(
                    document_id=document.id,
                    owner_id=document.owner_id,
                    tenant_id=document.tenant_id,
                    queue_name=queue_name,
                    status=JobStatus.QUEUED.value,
                    progress_percent=0,
                    current_stage="queued",
                )
            )
            await self._audit_repo.append(
                document_id=document.id,
                owner_id=document.owner_id,
                tenant_id=document.tenant_id,
                stage="ingestion",
                action="document_uploaded",
                actor=actor,
                details={
                    "filename": document.filename,
                    "sha256_hash": document.sha256_hash,
                    "queue_name": queue_name,
                },
            )
            await self._session.commit()
            return document, new_job

        if self._redis is None:
            return await _commit_new_record()

        lock_key = f"lock:ingest:{scope.dedup_namespace}:{document.sha256_hash}"
        try:
            async with distributed_lock(self._redis, lock_key, ttl_seconds=30):
                return await _commit_new_record()
        except DistributedLockError:
            await self._storage.delete(storage_key)
            return None, None

    async def reprocess_job(
        self,
        job_id: uuid.UUID,
        *,
        force: bool = False,
        actor: str = "api",
        scope: AccessScope | None = None,
    ) -> JobStatusResponse:
        """Create a fresh ProcessingJob for an existing failed or completed scoped document."""
        eff_scope = scope or build_unrestricted_scope()
        old_job = await self._job_repo.get_by_id(job_id, scope=eff_scope)
        if old_job is None:
            raise RecordNotFoundError(f"Job {job_id} not found.")

        doc = await self._doc_repo.get_by_id(old_job.document_id, scope=eff_scope)
        if doc is None:
            raise RecordNotFoundError(f"Document {old_job.document_id} not found.")

        if old_job.status == JobStatus.RUNNING.value and not force:
            return JobStatusResponse.model_validate(old_job)

        queue_name = self.select_queue(
            detected_format=DocumentFormat(doc.detected_format),
            size_bytes=doc.file_size_bytes,
        )
        await self._doc_repo.update_status_with_lock(
            doc.id,
            expected_version=doc.version,
            new_status=DocumentStatus.QUEUED,
            error_message=None,
            scope=eff_scope,
        )
        new_job = await self._job_repo.create(
            ProcessingJob(
                document_id=doc.id,
                owner_id=doc.owner_id,
                tenant_id=doc.tenant_id,
                queue_name=queue_name,
                status=JobStatus.QUEUED.value,
                progress_percent=0,
                current_stage="requeued",
            )
        )
        await self._audit_repo.append(
            document_id=doc.id,
            owner_id=doc.owner_id,
            tenant_id=doc.tenant_id,
            stage="job",
            action="job_reprocessed",
            actor=actor,
            details={"previous_job_id": str(old_job.id), "new_job_id": str(new_job.id)},
        )
        await self._session.commit()

        task_id = self._dispatcher.dispatch_document(
            document_id=str(doc.id),
            job_id=str(new_job.id),
            queue_name=queue_name,
        )
        await self._job_repo.set_celery_task_id(new_job.id, task_id)
        await self._session.commit()
        await self._session.refresh(new_job)
        await self._invalidate_document_caches(doc.id)
        return JobStatusResponse.model_validate(new_job)

    async def _invalidate_document_caches(self, document_id: uuid.UUID) -> None:
        """Clear list, detail, and search Redis caches when a document changes state."""
        if self._redis is not None:
            await cache_delete_prefix(self._redis, f"doc:detail:{document_id}:")
            await cache_delete_prefix(self._redis, "docs:list:")
            await cache_delete_prefix(self._redis, "search:")

    async def reprocess_document(
        self,
        document_id: uuid.UUID,
        *,
        force: bool = False,
        actor: str = "api",
        scope: AccessScope | None = None,
    ) -> JobStatusResponse:
        """Create and dispatch a reprocessing job for an active scoped document."""
        eff_scope = scope or build_unrestricted_scope()
        doc = await self._doc_repo.get_by_id(document_id, scope=eff_scope)
        if doc is None:
            raise RecordNotFoundError(f"Document {document_id} not found.")

        latest_job = await self._job_repo.get_latest_for_document(document_id, scope=eff_scope)
        if latest_job is not None:
            return await self.reprocess_job(
                latest_job.id,
                force=force,
                actor=actor,
                scope=eff_scope,
            )

        queue_name = self.select_queue(
            detected_format=DocumentFormat(doc.detected_format),
            size_bytes=doc.file_size_bytes,
        )
        new_job = await self._job_repo.create(
            ProcessingJob(
                document_id=doc.id,
                owner_id=doc.owner_id,
                tenant_id=doc.tenant_id,
                queue_name=queue_name,
                status=JobStatus.QUEUED.value,
                progress_percent=0,
                current_stage="requeued",
            )
        )
        await self._session.commit()
        task_id = self._dispatcher.dispatch_document(
            document_id=str(doc.id),
            job_id=str(new_job.id),
            queue_name=queue_name,
        )
        await self._job_repo.set_celery_task_id(new_job.id, task_id)
        await self._session.commit()
        await self._session.refresh(new_job)
        await self._invalidate_document_caches(doc.id)
        return JobStatusResponse.model_validate(new_job)
