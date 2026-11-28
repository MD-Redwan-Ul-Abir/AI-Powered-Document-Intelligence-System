"""Liveness and readiness probes checking PostgreSQL, Redis, and Celery workers."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    enforce_rate_limit,
    get_current_principal,
    get_db_session,
    get_redis,
    require_min_role,
    resolve_access_scope,
)
from app.core.config import Settings, get_settings
from app.core.logging import sanitize_error_message
from app.core.redis import RedisClient
from app.core.security import AuthPrincipal
from app.db.models import (
    Document,
    ExtractionRecord,
    ProcessingJob,
    ReconciliationRecord,
    UserRole,
)
from app.schemas.api_responses import (
    DependencyHealth,
    HealthProbeResponse,
    SystemMetricsSummaryResponse,
)
from app.workers.celery_app import celery_app

router = APIRouter()
metrics_router = APIRouter()


@router.get("/live", response_model=HealthProbeResponse)
async def liveness_probe(
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> HealthProbeResponse:
    """Lightweight liveness check verifying the API process is responsive."""
    return HealthProbeResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
    )


def _format_probe_error(exc: Exception, *, fallback: str, debug: bool) -> str:
    """Return sanitized probe error text in debug mode or a generic message otherwise."""
    return sanitize_error_message(exc, max_length=200) if debug else fallback


async def _check_database(session: AsyncSession, *, debug: bool = False) -> DependencyHealth:
    """Verify PostgreSQL/database connectivity via SELECT 1."""
    try:
        await session.execute(text("SELECT 1"))
        return DependencyHealth(status="ok")
    except Exception as exc:
        return DependencyHealth(
            status="unhealthy",
            detail=_format_probe_error(
                exc,
                fallback="Database connectivity check failed.",
                debug=debug,
            ),
        )


async def _check_redis(redis: RedisClient, *, debug: bool = False) -> DependencyHealth:
    """Verify Redis connectivity via PING."""
    try:
        pong = await redis.ping()
        return DependencyHealth(status="ok" if pong else "unhealthy")
    except Exception as exc:
        return DependencyHealth(
            status="unhealthy",
            detail=_format_probe_error(
                exc,
                fallback="Redis connectivity check failed.",
                debug=debug,
            ),
        )


async def _check_celery_workers(*, debug: bool = False) -> DependencyHealth:
    """Check active Celery workers without blocking the event loop."""
    try:
        inspector = celery_app.control.inspect(timeout=0.5)
        reply = await asyncio.to_thread(inspector.ping)
        if reply:
            return DependencyHealth(status="ok", detail=f"{len(reply)} worker(s) active")
        return DependencyHealth(status="degraded", detail="No Celery workers responded")
    except Exception as exc:
        return DependencyHealth(
            status="degraded",
            detail=_format_probe_error(
                exc,
                fallback="Celery worker inspection failed.",
                debug=debug,
            ),
        )


@router.get("", response_model=HealthProbeResponse)
@router.get("/ready", response_model=HealthProbeResponse)
async def readiness_probe(
    request: Request,
    response: Response,
    include_workers: bool = False,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> HealthProbeResponse:
    """Readiness check; worker inspection (?include_workers=true) requires reviewer+ auth."""
    if include_workers:
        principal = await get_current_principal(
            x_api_key=x_api_key,
            authorization=authorization,
            session=session,
            redis=redis,
            settings=settings,
        )
        if not principal.has_min_role(UserRole.REVIEWER):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Requires role 'reviewer' or higher to inspect workers.",
            )
        await enforce_rate_limit(
            request=request,
            principal=principal,
            redis=redis,
            settings=settings,
        )

    db_health, redis_health = await asyncio.gather(
        _check_database(session, debug=settings.debug),
        _check_redis(redis, debug=settings.debug),
    )
    checks: dict[str, DependencyHealth] = {
        "database": db_health,
        "redis": redis_health,
    }
    if include_workers:
        checks["celery"] = await _check_celery_workers(debug=settings.debug)

    core_healthy = db_health.status == "ok" and redis_health.status == "ok"
    if not core_healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthProbeResponse(
        status="ready" if core_healthy else "not_ready",
        service=settings.app_name,
        version=settings.app_version,
        checks=checks,
    )


@metrics_router.get("/summary", response_model=SystemMetricsSummaryResponse)
async def get_metrics_summary(
    principal: AuthPrincipal = Depends(require_min_role(UserRole.REVIEWER)),  # noqa: B008
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> SystemMetricsSummaryResponse:
    """Return aggregated active counts scoped to caller tenant/ownership boundaries."""
    scope = await resolve_access_scope(principal, session)
    doc_rows = (
        await session.execute(
            select(Document.status, func.count(Document.id))
            .where(*scope.scope_filters(Document))
            .group_by(Document.status)
        )
    ).all()
    docs_by_status = {str(status_val): int(cnt) for status_val, cnt in doc_rows}

    job_rows = (
        await session.execute(
            select(ProcessingJob.status, func.count(ProcessingJob.id))
            .where(*scope.scope_filters(ProcessingJob))
            .group_by(ProcessingJob.status)
        )
    ).all()
    jobs_by_status = {str(status_val): int(cnt) for status_val, cnt in job_rows}

    total_extractions = int(
        (
            await session.execute(
                select(func.count(ExtractionRecord.id)).where(
                    *scope.scope_filters(ExtractionRecord)
                )
            )
        ).scalar_one()
    )
    pending_reviews = int(
        (
            await session.execute(
                select(func.count(ExtractionRecord.id)).where(
                    ExtractionRecord.needs_manual_review.is_(True),
                    *scope.scope_filters(ExtractionRecord),
                )
            )
        ).scalar_one()
    )
    unresolved_recon = int(
        (
            await session.execute(
                select(func.count(ReconciliationRecord.id)).where(
                    ReconciliationRecord.needs_manual_review.is_(True),
                    *scope.scope_filters(ReconciliationRecord),
                )
            )
        ).scalar_one()
    )

    return SystemMetricsSummaryResponse(
        total_documents=sum(docs_by_status.values()),
        documents_by_status=docs_by_status,
        total_extractions=total_extractions,
        pending_review_extractions=pending_reviews,
        total_jobs=sum(jobs_by_status.values()),
        jobs_by_status=jobs_by_status,
        unresolved_reconciliations=unresolved_recon,
    )
