"""FastAPI application factory, lifespan hooks, correlation middleware, and error handlers."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from app.api.v1.auth import load_register_page_html
from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, correlation_id_var, sanitize_error_message
from app.core.redis import RedisClient, close_redis_client, create_redis_client
from app.core.security import CodedHTTPException, RateLimitExceededError
from app.db.session import create_async_engine_from_settings, create_session_factory
from app.repositories.exceptions import (
    DuplicateRecordError,
    OptimisticLockError,
    RecordNotFoundError,
)
from document_pipeline.exceptions import (
    CorruptedFileError,
    DocumentProcessingError,
    UnsupportedFormatError,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
    from starlette.responses import Response

logger = logging.getLogger(__name__)


def _register_exception_handlers(app: FastAPI) -> None:
    """Register deterministic domain-to-HTTP exception mappings."""

    @app.exception_handler(CorruptedFileError)
    async def handle_corrupted_file(
        _request: Request,
        exc: CorruptedFileError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": sanitize_error_message(exc), "error_code": "CORRUPTED_FILE"},
        )

    @app.exception_handler(UnsupportedFormatError)
    async def handle_unsupported_format(
        _request: Request,
        exc: UnsupportedFormatError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            content={"detail": sanitize_error_message(exc), "error_code": "UNSUPPORTED_FORMAT"},
        )

    @app.exception_handler(DocumentProcessingError)
    async def handle_processing_error(
        _request: Request,
        exc: DocumentProcessingError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": sanitize_error_message(exc),
                "error_code": "DOCUMENT_PROCESSING_ERROR",
            },
        )

    @app.exception_handler(RecordNotFoundError)
    async def handle_not_found(
        _request: Request,
        exc: RecordNotFoundError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc), "error_code": "NOT_FOUND"},
        )

    @app.exception_handler(OptimisticLockError)
    async def handle_optimistic_lock(
        _request: Request,
        exc: OptimisticLockError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc), "error_code": "VERSION_CONFLICT"},
        )

    @app.exception_handler(DuplicateRecordError)
    async def handle_duplicate(
        _request: Request,
        exc: DuplicateRecordError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc), "error_code": "DUPLICATE_RECORD"},
        )

    @app.exception_handler(CodedHTTPException)
    async def handle_coded_http(
        _request: Request,
        exc: CodedHTTPException,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "error_code": exc.error_code},
            headers=exc.headers,
        )

    @app.exception_handler(RateLimitExceededError)
    async def handle_rate_limit(
        _request: Request,
        exc: RateLimitExceededError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": str(exc), "error_code": "RATE_LIMIT_EXCEEDED"},
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        _request: Request,
        exc: Exception,
    ) -> JSONResponse:
        logger.exception(
            "Unhandled application error",
            extra={"error": sanitize_error_message(exc)},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error.", "error_code": "INTERNAL_SERVER_ERROR"},
        )


def create_app(
    *,
    settings: Settings | None = None,
    session_factory_override: async_sessionmaker[Any] | None = None,
    redis_override: RedisClient | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application with graceful lifespan hooks."""
    cfg = settings or get_settings()
    cfg.validate_production_security()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        cfg.validate_production_security()
        cfg.storage_local_path.mkdir(parents=True, exist_ok=True)
        owns_engine = session_factory_override is None
        owns_redis = redis_override is None

        engine: AsyncEngine | None = None
        if session_factory_override is not None:
            application.state.session_factory = session_factory_override
        else:
            engine = create_async_engine_from_settings(cfg)
            application.state.session_factory = create_session_factory(engine)

        redis_client = redis_override or create_redis_client(cfg)
        application.state.redis = redis_client

        logger.info("Application started", extra={"environment": cfg.environment})
        try:
            yield
        finally:
            if owns_redis:
                await close_redis_client(redis_client)
            if owns_engine and engine is not None:
                await engine.dispose()
            logger.info("Application shutdown complete")

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        debug=cfg.debug,
        docs_url=None if cfg.is_production else "/docs",
        redoc_url=None if cfg.is_production else "/redoc",
        openapi_url=None if cfg.is_production else "/openapi.json",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-API-Key",
            "Idempotency-Key",
            "X-Correlation-ID",
        ],
        expose_headers=["X-Correlation-ID", "Retry-After", "Content-Disposition"],
    )

    @application.middleware("http")
    async def correlation_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        cid = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        token = correlation_id_var.set(cid)
        try:
            response = await call_next(request)
            response.headers["X-Correlation-ID"] = cid
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            return response
        finally:
            correlation_id_var.reset(token)

    _register_exception_handlers(application)
    application.include_router(api_v1_router, prefix=cfg.api_v1_prefix)

    @application.get("/register", response_class=HTMLResponse, include_in_schema=False)
    async def root_registration_page() -> HTMLResponse:
        """Serve the self-service registration page at /register."""
        return HTMLResponse(
            content=load_register_page_html(),
            headers={"Cache-Control": "no-store"},
        )

    return application


app: FastAPI = create_app()
