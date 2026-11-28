"""FastAPI dependency providers for DB sessions, Redis, auth, RBAC, and services."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.redis import RedisClient
from app.core.security import (
    AccessScope,
    AuthPrincipal,
    CodedHTTPException,
    RedisRateLimiter,
    extract_client_identifier,
    is_revoked_in_redis,
    verify_auth_header,
)
from app.db.models import UserRole
from app.repositories.user_repo import UserRepository, UserSessionRepository
from app.services.admin_service import AdminService
from app.services.auth_service import (
    AuthService,
    NoopPasswordResetNotifier,
    PasswordResetNotifier,
)
from app.services.export_service import ExportService
from app.services.ingestion_service import IngestionService, JobDispatcher
from app.services.llm_clients import EmbeddingProvider, build_embedding_provider
from app.services.review_service import ReconciliationService, ReviewService
from app.services.search_service import SearchService
from app.services.storage import LocalStorageBackend, StorageBackend
from app.workers.celery_app import get_job_dispatcher


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a request-scoped async SQLAlchemy session from app state."""
    session_factory = cast(
        "async_sessionmaker[AsyncSession]",
        request.app.state.session_factory,
    )
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


def get_redis(request: Request) -> RedisClient:
    """Return the shared async Redis client from app state."""
    return cast("RedisClient", request.app.state.redis)


def get_storage_backend(
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> StorageBackend:
    """Return configured StorageBackend instance."""
    return LocalStorageBackend(settings.storage_local_path)


def get_dispatcher() -> JobDispatcher:
    """Return configured JobDispatcher instance."""
    return get_job_dispatcher()


def get_embedding_provider(
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> EmbeddingProvider:
    """Return configured EmbeddingProvider instance."""
    return build_embedding_provider(settings)


async def get_current_principal(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> AuthPrincipal:
    """Authenticate caller, verify Redis/DB token revocation, and enforce active user state."""
    principal = verify_auth_header(
        settings=settings,
        x_api_key=x_api_key,
        authorization=authorization,
    )
    if principal.method != "jwt":
        return principal

    if await is_revoked_in_redis(redis, jti=principal.jti, session_id=principal.session_id):
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token or session has been revoked.",
            error_code="TOKEN_REVOKED",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if principal.user_id is None:
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token subject.",
            error_code="TOKEN_INVALID",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = await UserRepository(session).get_by_id(principal.user_id)
    if user is None or not user.is_active or user.deleted_at is not None:
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive or no longer exists.",
            error_code="TOKEN_REVOKED",
            headers={"WWW-Authenticate": "Bearer"},
        )

    session_repo = UserSessionRepository(session)
    if principal.session_id is not None:
        family_status = await session_repo.get_family_status(
            principal.session_id,
            now=datetime.now(UTC),
        )
        if family_status == "expired":
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has expired.",
                error_code="TOKEN_EXPIRED",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if family_status != "active":
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session has been revoked.",
                error_code="TOKEN_REVOKED",
                headers={"WWW-Authenticate": "Bearer"},
            )

    if principal.jti and await session_repo.is_access_jti_revoked(principal.jti):
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked.",
            error_code="TOKEN_REVOKED",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return AuthPrincipal(
        subject=str(user.id),
        method="jwt",
        user_id=user.id,
        email=user.email,
        role=UserRole(user.role),
        tenant_id=user.tenant_id,
        manager_id=user.manager_id,
        jti=principal.jti,
        session_id=principal.session_id,
        expires_at=principal.expires_at,
    )


async def enforce_rate_limit(
    request: Request,
    principal: AuthPrincipal = Depends(get_current_principal),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> AuthPrincipal:
    """Enforce per-client sliding-window rate limits via Redis."""
    if not settings.rate_limit_enabled:
        return principal
    limiter = RedisRateLimiter(
        redis,
        requests_per_minute=settings.rate_limit_requests_per_minute,
    )
    client_key = extract_client_identifier(request, principal, settings=settings)
    await limiter.check_rate_limit(client_key)
    return principal


async def enforce_public_rate_limit(
    request: Request,
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> None:
    """Apply IP-based Redis rate limiting to public auth endpoints."""
    if not settings.rate_limit_enabled:
        return
    limiter = RedisRateLimiter(
        redis,
        requests_per_minute=settings.rate_limit_requests_per_minute,
    )
    anon = AuthPrincipal(subject="anonymous", method="disabled", role=UserRole.VIEWER)
    client_key = f"public:{extract_client_identifier(request, anon, settings=settings)}"
    await limiter.check_rate_limit(client_key)


def _build_role_guard(
    predicate: Callable[[AuthPrincipal], bool],
    *,
    detail: str,
) -> Callable[[AuthPrincipal], AuthPrincipal]:
    """Build a FastAPI dependency enforcing rate limits and an RBAC predicate."""

    def _guard(
        principal: AuthPrincipal = Depends(enforce_rate_limit),  # noqa: B008
    ) -> AuthPrincipal:
        if not predicate(principal):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=detail,
            )
        return principal

    return _guard


def require_roles(*allowed_roles: UserRole) -> Callable[[AuthPrincipal], AuthPrincipal]:
    """Allow access only to callers holding one of the explicitly allowed roles."""
    allowed = frozenset(allowed_roles)
    return _build_role_guard(
        lambda principal: principal.role in allowed,
        detail="Insufficient role permissions for this resource.",
    )


def require_min_role(min_role: UserRole) -> Callable[[AuthPrincipal], AuthPrincipal]:
    """Allow access only to callers whose role hierarchy meets min_role."""
    return _build_role_guard(
        lambda principal: principal.has_min_role(min_role),
        detail=f"Requires role '{min_role.value}' or higher.",
    )


def assert_hierarchy_access(
    actor: AuthPrincipal,
    *,
    target_user_id: UUID,
    target_manager_id: UUID | None,
    target_tenant_id: UUID | None,
) -> None:
    """Raise HTTP 403 if actor cannot access target user under role/manager hierarchy."""
    if not actor.can_access_subordinate(
        target_user_id=target_user_id,
        target_manager_id=target_manager_id,
        target_tenant_id=target_tenant_id,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient hierarchy or tenant permissions for target user.",
        )


async def resolve_access_scope(
    principal: AuthPrincipal,
    session: AsyncSession,
) -> AccessScope:
    """Resolve authoritative ownership, tenant, and hierarchy AccessScope for a principal."""
    if principal.method in ("disabled", "api_key") and principal.user_id is None:
        return AccessScope(allow_all=True, cache_namespace="global")

    if principal.role == UserRole.ADMIN and principal.tenant_id is None:
        ns = (
            f"t_global:u_{principal.user_id}:admin"
            if principal.user_id is not None
            else "global"
        )
        return AccessScope(
            allow_all=True,
            actor_user_id=principal.user_id,
            cache_namespace=ns,
        )

    tenant_label = str(principal.tenant_id) if principal.tenant_id is not None else "no_tenant"
    if principal.role == UserRole.ADMIN:
        return AccessScope(
            allow_all=False,
            restrict_tenant=True,
            tenant_id=principal.tenant_id,
            allowed_owner_ids=None,
            actor_user_id=principal.user_id,
            cache_namespace=f"t_{tenant_label}:u_{principal.user_id}:admin",
        )

    if principal.user_id is None:
        return AccessScope(
            allow_all=False,
            restrict_tenant=True,
            tenant_id=principal.tenant_id,
            allowed_owner_ids=frozenset(),
            cache_namespace=f"t_{tenant_label}:anon",
        )

    if principal.role == UserRole.REVIEWER:
        subordinates = await UserRepository(session).list_subordinate_ids(
            principal.user_id,
            tenant_id=principal.tenant_id,
        )
        owner_set = frozenset({principal.user_id, *subordinates})
    else:
        owner_set = frozenset({principal.user_id})

    return AccessScope(
        allow_all=False,
        restrict_tenant=True,
        tenant_id=principal.tenant_id,
        allowed_owner_ids=owner_set,
        actor_user_id=principal.user_id,
        cache_namespace=f"t_{tenant_label}:u_{principal.user_id}:{principal.role.value}",
    )


def get_password_reset_notifier() -> PasswordResetNotifier:
    """Return configured PasswordResetNotifier dependency."""
    return NoopPasswordResetNotifier()


def get_auth_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    reset_notifier: PasswordResetNotifier = Depends(get_password_reset_notifier),  # noqa: B008
) -> AuthService:
    """Provide request-scoped AuthService."""
    return AuthService(
        session=session,
        settings=settings,
        redis=redis,
        reset_notifier=reset_notifier,
    )


def get_admin_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
) -> AdminService:
    """Provide request-scoped AdminService."""
    return AdminService(session=session, settings=settings, redis=redis)


def get_ingestion_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    storage: StorageBackend = Depends(get_storage_backend),  # noqa: B008
    dispatcher: JobDispatcher = Depends(get_dispatcher),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
) -> IngestionService:
    """Provide request-scoped IngestionService."""
    return IngestionService(
        session=session,
        storage=storage,
        dispatcher=dispatcher,
        settings=settings,
        redis=redis,
    )


def get_search_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    embedding_provider: EmbeddingProvider = Depends(get_embedding_provider),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> SearchService:
    """Provide request-scoped SearchService."""
    return SearchService(
        session=session,
        embedding_provider=embedding_provider,
        redis=redis,
        cache_ttl_seconds=settings.redis_cache_ttl_seconds,
    )


def get_review_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
) -> ReviewService:
    """Provide request-scoped ReviewService."""
    return ReviewService(session=session, settings=settings, redis=redis)


def get_reconciliation_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
    redis: RedisClient = Depends(get_redis),  # noqa: B008
) -> ReconciliationService:
    """Provide request-scoped ReconciliationService."""
    return ReconciliationService(session=session, redis=redis)


def get_export_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> ExportService:
    """Provide request-scoped ExportService."""
    return ExportService(session=session)
