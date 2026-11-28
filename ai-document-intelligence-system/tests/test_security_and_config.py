"""Targeted security, credential-redaction, proxy rate-limit, and production-config tests."""

from __future__ import annotations

import logging
import time
import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import fakeredis.aioredis
import httpx
import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from ai_engine.extractor import ExtractionError, TransientLLMError
from app.core.config import Settings, get_settings
from app.core.logging import StructuredJSONFormatter, sanitize_error_message
from app.core.redis import close_redis_client
from app.core.security import (
    AuthPrincipal,
    RateLimitExceededError,
    RedisRateLimiter,
    extract_client_identifier,
    verify_auth_header,
)
from app.db.models import Document, ProcessingJob, UserRole
from app.main import create_app
from app.repositories.audit_repo import AuditLogRepository
from app.services.llm_clients import (
    DeterministicHashEmbeddingClient,
    FallbackEmbeddingProvider,
    GeminiEmbeddingClient,
    GeminiHTTPXClient,
)
from app.services.pipeline_runner import PipelineRunner
from app.services.storage import LocalStorageBackend
from tests.conftest import make_digital_pdf_bytes

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def _make_request(*, client_host: str, x_forwarded_for: str | None = None) -> Request:
    """Build a minimal Starlette Request with client IP and optional X-Forwarded-For."""
    headers: list[tuple[bytes, bytes]] = []
    if x_forwarded_for is not None:
        headers.append((b"x-forwarded-for", x_forwarded_for.encode("latin-1")))
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/documents",
        "headers": headers,
        "client": (client_host, 12345),
    }
    return Request(scope)


def test_gemini_httpx_client_uses_header_and_sanitizes_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GeminiHTTPXClient sends x-goog-api-key header, no URL key, and sanitizes errors."""
    fake_secret = "AIzaSyFakeSecretKey1234567890abcdef"
    captured: dict[str, Any] = {}

    class _FakeSyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _FakeSyncClient:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            json: dict[str, Any],
            headers: dict[str, str],
        ) -> httpx.Response:
            captured["url"] = url
            captured["headers"] = headers
            req = httpx.Request("POST", url, headers=headers)
            return httpx.Response(
                status_code=503,
                request=req,
                text=(
                    f"Upstream failure for https://example.com?key={fake_secret} "
                    f"x-goog-api-key: {fake_secret} Bearer secretTok123"
                ),
            )

    monkeypatch.setattr(httpx, "Client", _FakeSyncClient)

    client = GeminiHTTPXClient(api_key=fake_secret)
    with pytest.raises(TransientLLMError) as exc_info:
        client.extract_structured(
            system_prompt="sys",
            user_prompt="usr",
            response_schema=Settings,  # type: ignore[arg-type]
            model_name="gemini-4-hydrogen",
            temperature=0.0,
            timeout_seconds=10.0,
        )

    assert "?key=" not in captured["url"]
    assert captured["headers"] == {"x-goog-api-key": fake_secret}
    msg = str(exc_info.value)
    assert fake_secret not in msg
    assert "secretTok123" not in msg
    assert "[REDACTED]" in msg


async def test_gemini_embedding_client_uses_header_and_sanitizes_network_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GeminiEmbeddingClient avoids URL key and FallbackEmbeddingProvider redacts logs."""
    fake_secret = "AIzaSyEmbedSecretKey1234567890abcdef"
    captured: dict[str, Any] = {}

    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(
            self,
            url: str,
            *,
            json: dict[str, Any],
            headers: dict[str, str],
        ) -> httpx.Response:
            captured["url"] = url
            captured["headers"] = headers
            req = httpx.Request("POST", f"{url}?key={fake_secret}")
            raise httpx.ConnectError(
                f"Connect failed for https://example.com?key={fake_secret}",
                request=req,
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    primary = GeminiEmbeddingClient(api_key=fake_secret, dimensions=16)
    provider = FallbackEmbeddingProvider(
        primary=primary,
        fallback=DeterministicHashEmbeddingClient(dimensions=16),
    )

    vec = await provider.embed_text("Acme invoice 100.00")
    assert len(vec) == 16
    assert "?key=" not in captured["url"]
    assert captured["headers"] == {"x-goog-api-key": fake_secret}

    sanitized = sanitize_error_message(
        f"postgres://postgres:superpw@db:5432/app https://host?key={fake_secret}"
    )
    assert fake_secret not in sanitized
    assert "superpw" not in sanitized
    assert "[REDACTED]" in sanitized

    formatter = StructuredJSONFormatter()
    record = logging.LogRecord(
        name="test",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg=f"Failed request Bearer tokABC12345 {fake_secret}",
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    assert fake_secret not in formatted
    assert "tokABC12345" not in formatted


async def test_pipeline_failure_sanitizes_error_in_db_and_audit_log(
    api_client: AsyncClient,
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify PipelineRunner failure scrubs secrets before DB persistence and API exposure."""
    secret_url = "https://generativelanguage.googleapis.com/v1beta/x?key=AIzaSyLeakySecret1234567890"
    fake_db_url = "postgresql+asyncpg://postgres:TopSecretDBPass@postgres:5432/doc_intelligence"

    class _BoomLLMClient:
        def extract_structured(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            response_schema: type[Any],
            model_name: str,
            temperature: float,
            timeout_seconds: float,
        ) -> str:
            raise TransientLLMError(f"Network error {secret_url} and {fake_db_url}")

    pdf_bytes = make_digital_pdf_bytes("INVOICE INV-FAIL-1\nTotal: 100.00 USD")
    up = await api_client.post(
        "/api/v1/documents/upload",
        files={"files": ("boom.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 202
    doc_id = uuid.UUID(up.json()[0]["document_id"])
    job_id = uuid.UUID(up.json()[0]["job_id"])

    async with session_factory() as session:
        runner = PipelineRunner(
            session=session,
            storage=LocalStorageBackend(test_settings.storage_local_path),
            settings=test_settings.model_copy(
                update={
                    "llm_max_retries": 1,
                    "llm_fallback_model_name": None,
                }
            ),
            llm_client=_BoomLLMClient(),
            embedding_provider=DeterministicHashEmbeddingClient(768),
        )
        with pytest.raises(ExtractionError):
            await runner.process_document(document_id=doc_id, job_id=job_id)

        refreshed_doc = await session.get(Document, doc_id)
        refreshed_job = await session.get(ProcessingJob, job_id)
        audits = await AuditLogRepository(session).list_by_document(doc_id)

        assert refreshed_doc is not None and refreshed_doc.error_message is not None
        assert "AIzaSyLeakySecret" not in refreshed_doc.error_message
        assert "TopSecretDBPass" not in refreshed_doc.error_message
        assert "[REDACTED]" in refreshed_doc.error_message

        assert refreshed_job is not None and refreshed_job.error_message is not None
        assert "AIzaSyLeakySecret" not in refreshed_job.error_message
        assert "TopSecretDBPass" not in refreshed_job.error_message

        assert any(
            entry.action == "processing_failed"
            and "AIzaSyLeakySecret" not in str(entry.details)
            and "TopSecretDBPass" not in str(entry.details)
            for entry in audits
        )

    detail_resp = await api_client.get(f"/api/v1/documents/{doc_id}")
    assert detail_resp.status_code == 200
    detail_err = detail_resp.json()["error_message"]
    assert "AIzaSyLeakySecret" not in detail_err
    assert "TopSecretDBPass" not in detail_err
    assert "[REDACTED]" in detail_err


def test_production_config_fails_fast_on_insecure_defaults(tmp_path: Path) -> None:
    """Verify Settings and create_app reject weak/default secrets or disabled auth in prod."""
    valid_prod_kwargs: dict[str, Any] = {
        "environment": "production",
        "auth_enabled": True,
        "debug": False,
        "api_key": "prod-strong-api-key-123456",
        "jwt_secret_key": "prod-strong-jwt-signing-secret-32-bytes-minimum!",
        "postgres_password": "StrongProdPassword!2026",
        "database_url_override": None,
        "redis_url": "redis://:StrongProdRedis!2026@redis:6379/0",
        "gemini_api_key": "real-gemini-prod-credential-val",
        "openai_api_key": None,
        "cors_allowed_origins": "https://app.example.com",
        "password_reset_expose_dev_token": False,
        "storage_local_path": tmp_path / "uploads",
    }

    prod_settings = Settings(**valid_prod_kwargs)
    assert prod_settings.is_production is True

    app = create_app(settings=prod_settings)
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.openapi_url is None

    bad_overrides: list[dict[str, Any]] = [
        {"auth_enabled": False},
        {"debug": True},
        {"jwt_secret_key": "change-me-in-production"},
        {"jwt_secret_key": "too-short"},
        {"api_key": None},
        {"api_key": "change-me-api-key"},
        {"postgres_password": "change-me-in-production"},
        {"redis_url": "redis://redis:6379/0"},
        {"redis_url": "redis://:change-me@redis:6379/0"},
        {"gemini_api_key": None, "openai_api_key": None},
        {"cors_allowed_origins": "*"},
    ]
    for override in bad_overrides:
        candidate = dict(valid_prod_kwargs)
        candidate.update(override)
        with pytest.raises(ValueError, match="Production configuration invalid"):
            Settings(**candidate)

    # Also fail fast on model_copy mutation passed into create_app
    mutated = prod_settings.model_copy(update={"auth_enabled": False})
    with pytest.raises(ValueError, match="AUTH_ENABLED must be true"):
        create_app(settings=mutated)


def test_verify_auth_header_constant_time_and_jwt_claims() -> None:
    """Verify HMAC comparison, non-ASCII safe API key rejection, and strict JWT claims."""
    settings = Settings(
        environment="test",
        auth_enabled=True,
        api_key="ascii-secret-api-key-1234",
        jwt_secret_key="test-jwt-secret-key-at-least-32-bytes!",
        jwt_algorithm="HS256",
    )

    principal = verify_auth_header(
        settings=settings,
        x_api_key="ascii-secret-api-key-1234",
        authorization=None,
    )
    assert principal == AuthPrincipal(
        subject="api_key_user",
        method="api_key",
        role=UserRole.ADMIN,
    )

    # Non-ASCII API key should cleanly fail 401 without raising TypeError in compare_digest
    with pytest.raises(Exception) as exc_non_ascii:
        verify_auth_header(settings=settings, x_api_key="clé-secrète", authorization=None)
    assert getattr(exc_non_ascii.value, "status_code", None) == 401

    # Blank sub claim should be rejected with 401
    blank_sub = jwt.encode(
        {"sub": "   ", "jti": "jti-blank", "exp": int(time.time()) + 300},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(Exception) as exc_blank_sub:
        verify_auth_header(settings=settings, x_api_key=None, authorization=f"Bearer {blank_sub}")
    assert getattr(exc_blank_sub.value, "status_code", None) == 401

    # Refresh tokens must never be accepted as Bearer access tokens
    refresh_jwt = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "jti": "jti-ref",
            "sid": str(uuid.uuid4()),
            "type": "refresh",
            "exp": int(time.time()) + 300,
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(Exception) as exc_refresh:
        verify_auth_header(settings=settings, x_api_key=None, authorization=f"Bearer {refresh_jwt}")
    assert getattr(exc_refresh.value, "status_code", None) == 401


def test_trusted_proxy_validation_prevents_xff_spoofing() -> None:
    """Verify X-Forwarded-For is ignored unless client host is in trusted_proxy_ips."""
    anon = AuthPrincipal(subject="anonymous", method="disabled")
    req_from_attacker = _make_request(
        client_host="198.51.100.10",
        x_forwarded_for="203.0.113.99",
    )

    no_proxy_settings = Settings(environment="test", trusted_proxy_ips="")
    assert (
        extract_client_identifier(req_from_attacker, anon, settings=no_proxy_settings)
        == "198.51.100.10"
    )

    proxy_settings = Settings(
        environment="test",
        trusted_proxy_ips="10.0.0.0/8,127.0.0.1",
    )
    assert (
        extract_client_identifier(req_from_attacker, anon, settings=proxy_settings)
        == "198.51.100.10"
    )

    req_from_proxy = _make_request(
        client_host="10.1.2.3",
        x_forwarded_for="1.1.1.1, 203.0.113.42, 10.2.3.4",
    )
    assert (
        extract_client_identifier(req_from_proxy, anon, settings=proxy_settings)
        == "203.0.113.42"
    )


async def test_atomic_rate_limiter_lua_and_pipeline_paths() -> None:
    """Verify RedisRateLimiter sets TTL atomically across both Lua and pipeline paths."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        limiter = RedisRateLimiter(fake_redis, requests_per_minute=2)
        await limiter.check_rate_limit("client-a")
        await limiter.check_rate_limit("client-a")
        with pytest.raises(RateLimitExceededError):
            await limiter.check_rate_limit("client-a")

        keys = [k async for k in fake_redis.scan_iter(match="ratelimit:client-a:*")]
        assert len(keys) == 1
        assert await fake_redis.ttl(keys[0]) > 0
    finally:
        await close_redis_client(fake_redis)

    # Also test Lua eval execution path directly
    eval_calls: list[tuple[Any, ...]] = []

    async def _fake_eval(*args: Any) -> int:
        eval_calls.append(args)
        return len(eval_calls)

    lua_redis = SimpleNamespace(eval=_fake_eval)
    lua_limiter = RedisRateLimiter(lua_redis, requests_per_minute=1)  # type: ignore[arg-type]
    await lua_limiter.check_rate_limit("client-b")
    with pytest.raises(RateLimitExceededError):
        await lua_limiter.check_rate_limit("client-b")
    assert len(eval_calls) == 2


async def test_unhandled_exception_returns_redacted_500_json(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify unexpected errors return sanitized 500 JSON without leaking tracebacks."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    non_debug_settings = test_settings.model_copy(update={"debug": False})
    app = create_app(
        settings=non_debug_settings,
        session_factory_override=session_factory,
        redis_override=fake_redis,
    )

    @app.get("/_test_boom")
    async def _boom() -> None:
        raise RuntimeError("DB failed at postgresql://postgres:SecretPass!@db:5432/app")

    try:
        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app, raise_app_exceptions=False)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                resp = await client.get("/_test_boom")
                assert resp.status_code == 500
                assert resp.json() == {
                    "detail": "Internal server error.",
                    "error_code": "INTERNAL_SERVER_ERROR",
                }
    finally:
        await close_redis_client(fake_redis)


async def test_health_readiness_redacts_dependency_errors(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify /api/v1/health hides raw Redis credentials when debug=False or debug=True."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def _boom_ping() -> bool:
        raise ConnectionError("Failed connecting to redis://:SuperSecretRedis@redis:6379/0")

    monkeypatch.setattr(fake_redis, "ping", _boom_ping)

    non_debug_settings = test_settings.model_copy(update={"debug": False})
    debug_settings = test_settings.model_copy(update={"debug": True})

    non_debug_app = create_app(
        settings=non_debug_settings,
        session_factory_override=session_factory,
        redis_override=fake_redis,
    )
    non_debug_app.dependency_overrides[get_settings] = lambda: non_debug_settings

    debug_app = create_app(
        settings=debug_settings,
        session_factory_override=session_factory,
        redis_override=fake_redis,
    )
    debug_app.dependency_overrides[get_settings] = lambda: debug_settings

    try:
        async with (
            non_debug_app.router.lifespan_context(non_debug_app),
            AsyncClient(
                transport=ASGITransport(app=non_debug_app),
                base_url="http://testserver",
            ) as client,
        ):
            r1 = await client.get("/api/v1/health")
            assert r1.status_code == 503
            assert r1.json()["checks"]["redis"]["detail"] == "Redis connectivity check failed."

        async with (
            debug_app.router.lifespan_context(debug_app),
            AsyncClient(
                transport=ASGITransport(app=debug_app),
                base_url="http://testserver",
            ) as client,
        ):
            r2 = await client.get("/api/v1/health")
            assert r2.status_code == 503
            detail = r2.json()["checks"]["redis"]["detail"]
            assert "SuperSecretRedis" not in detail
            assert "[REDACTED]" in detail
    finally:
        await close_redis_client(fake_redis)
