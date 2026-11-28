"""Authentication, password hashing, JWT tokens, RBAC helpers, and Redis rate limiter."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import jwt
from fastapi import HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from redis.exceptions import RedisError, ResponseError
from sqlalchemy import false

from app.core.logging import sanitize_error_message
from app.db.models import ROLE_HIERARCHY, UserRole

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.core.redis import RedisClient

logger = logging.getLogger(__name__)

_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SCRYPT_N = 16_384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_MAXMEM = 32 * 1024 * 1024
_RATE_LIMIT_WINDOW_TTL_SECONDS = 65
_RATE_LIMIT_LUA_SCRIPT = """
local current = redis.call("incr", KEYS[1])
local ttl = redis.call("ttl", KEYS[1])
if current == 1 or ttl == -1 then
    redis.call("expire", KEYS[1], tonumber(ARGV[1]))
end
return current
"""


class AuthPrincipal(BaseModel):
    """Authenticated caller identity enriched with RBAC and hierarchy context."""

    model_config = ConfigDict(frozen=True)

    subject: str
    method: str
    user_id: UUID | None = None
    email: str | None = None
    role: UserRole = UserRole.VIEWER
    tenant_id: UUID | None = None
    manager_id: UUID | None = None
    jti: str | None = None
    session_id: UUID | None = None
    expires_at: datetime | None = None

    def has_min_role(self, min_role: UserRole) -> bool:
        """Return True when caller's role rank meets or exceeds min_role."""
        return ROLE_HIERARCHY.get(self.role, 0) >= ROLE_HIERARCHY[min_role]

    def can_access_subordinate(
        self,
        *,
        target_user_id: UUID,
        target_manager_id: UUID | None,
        target_tenant_id: UUID | None,
    ) -> bool:
        """Evaluate hierarchical access across self, direct reports, or tenant admins."""
        if self.role == UserRole.ADMIN and (
            self.tenant_id is None or self.tenant_id == target_tenant_id
        ):
            return True
        if self.user_id is not None and self.user_id == target_user_id:
            return True
        return (
            self.has_min_role(UserRole.REVIEWER)
            and self.user_id is not None
            and target_manager_id == self.user_id
            and (self.tenant_id is None or self.tenant_id == target_tenant_id)
        )


class AccessScope(BaseModel):
    """Data-isolation boundary enforced across queries, dedup, and Redis caches."""

    model_config = ConfigDict(frozen=True)

    allow_all: bool = False
    restrict_tenant: bool = False
    tenant_id: UUID | None = None
    allowed_owner_ids: frozenset[UUID] | None = None
    actor_user_id: UUID | None = None
    cache_namespace: str = "global"

    def scope_filters(self, model: Any, *, include_deleted: bool = False) -> list[Any]:
        """Build SQLAlchemy WHERE predicates enforcing soft-delete and ownership/tenant bounds."""
        clauses: list[Any] = []
        if not include_deleted and hasattr(model, "deleted_at"):
            clauses.append(model.deleted_at.is_(None))
        if self.allow_all:
            return clauses
        if self.restrict_tenant and hasattr(model, "tenant_id"):
            if self.tenant_id is None:
                clauses.append(model.tenant_id.is_(None))
            else:
                clauses.append(model.tenant_id == self.tenant_id)
        if self.allowed_owner_ids is not None and hasattr(model, "owner_id"):
            if not self.allowed_owner_ids:
                clauses.append(false())
            else:
                clauses.append(model.owner_id.in_(tuple(self.allowed_owner_ids)))
        return clauses

    def exact_owner_filters(self, model: Any, *, include_deleted: bool = False) -> list[Any]:
        """Build exact (tenant_id, owner_id) filters for deduplication isolation."""
        clauses: list[Any] = []
        if not include_deleted and hasattr(model, "deleted_at"):
            clauses.append(model.deleted_at.is_(None))
        if hasattr(model, "tenant_id"):
            clauses.append(
                model.tenant_id.is_(None)
                if self.tenant_id is None
                else model.tenant_id == self.tenant_id
            )
        if hasattr(model, "owner_id"):
            clauses.append(
                model.owner_id.is_(None)
                if self.actor_user_id is None
                else model.owner_id == self.actor_user_id
            )
        return clauses

    @property
    def dedup_namespace(self) -> str:
        """Stable key namespace identifying exact (tenant_id, owner_id) dedup bucket."""
        tenant_part = str(self.tenant_id) if self.tenant_id is not None else "none"
        owner_part = str(self.actor_user_id) if self.actor_user_id is not None else "none"
        return f"t_{tenant_part}:o_{owner_part}"


def build_unrestricted_scope() -> AccessScope:
    """Return global non-deleted AccessScope for internal workers or disabled auth."""
    return AccessScope(allow_all=True, cache_namespace="global")


class CodedHTTPException(HTTPException):
    """HTTPException carrying a stable machine-readable error_code."""

    def __init__(
        self,
        *,
        status_code: int,
        detail: str,
        error_code: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Initialize coded HTTP exception preserving standard HTTPException semantics."""
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.error_code = error_code


class RateLimitExceededError(Exception):
    """Raised when a client exceeds the configured request rate limit."""

    def __init__(self, retry_after_seconds: int) -> None:
        """Store Retry-After guidance for HTTP 429 responses."""
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"Rate limit exceeded. Retry after {retry_after_seconds}s.")


def sanitize_filename(raw_filename: str | None) -> str:
    """Strip directory traversal and unsafe characters from uploaded filenames."""
    if not raw_filename:
        return "document.bin"
    base_name = Path(raw_filename.replace("\\", "/")).name
    cleaned = _UNSAFE_FILENAME_RE.sub("_", base_name).strip("._")
    if not cleaned:
        return "document.bin"
    return cleaned[:200]


def escape_ilike_pattern(raw_value: str) -> str:
    """Escape SQL LIKE/ILIKE wildcard characters (\\, %, _) for literal substring matching."""
    return raw_value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def hash_password(password: str) -> str:
    """Hash a plaintext password with stdlib scrypt and random per-password salt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=32,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${derived.hex()}"


def verify_password(password: str, encoded_hash: str) -> bool:
    """Verify plaintext password against stored scrypt hash in constant time."""
    try:
        scheme, n_str, r_str, p_str, salt_hex, expected_hex = encoded_hash.split("$", 5)
        if scheme != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n_str),
            r=int(r_str),
            p=int(p_str),
            maxmem=_SCRYPT_MAXMEM,
            dklen=32,
        )
        return hmac.compare_digest(derived, bytes.fromhex(expected_hex))
    except (ValueError, TypeError):
        return False


def hash_token(raw_token: str) -> str:
    """Compute a deterministic SHA-256 hex digest for refresh token persistence."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_access_token(
    *,
    settings: Settings,
    user_id: UUID,
    role: UserRole,
    session_id: UUID,
    jti: str | None = None,
    tenant_id: UUID | None = None,
    expires_delta: timedelta | None = None,
) -> tuple[str, str, datetime]:
    """Mint a signed JWT access token returning (token, jti, expires_at)."""
    now = datetime.now(UTC)
    exp = now + (expires_delta or timedelta(minutes=settings.jwt_access_token_expire_minutes))
    token_jti = jti or secrets.token_hex(16)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "role": role.value,
        "sid": str(session_id),
        "jti": token_jti,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    if tenant_id is not None:
        payload["tenant_id"] = str(tenant_id)
    encoded = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return encoded, token_jti, exp


def create_refresh_token(
    *,
    settings: Settings,
    user_id: UUID,
    session_family_id: UUID,
    jti: str | None = None,
    expires_delta: timedelta | None = None,
) -> tuple[str, str, datetime]:
    """Mint a signed JWT refresh token returning (token, jti, expires_at)."""
    now = datetime.now(UTC)
    exp = now + (expires_delta or timedelta(days=settings.jwt_refresh_token_expire_days))
    token_jti = jti or secrets.token_hex(16)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "sid": str(session_family_id),
        "jti": token_jti,
        "type": "refresh",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    encoded = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return encoded, token_jti, exp


def decode_refresh_token(*, settings: Settings, token: str) -> dict[str, Any]:
    """Decode and validate a signed refresh JWT requiring type='refresh'."""
    if not token or not settings.jwt_secret_key:
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token.",
            error_code="TOKEN_INVALID",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "sub", "jti", "sid"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has expired.",
            error_code="TOKEN_EXPIRED",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.PyJWTError as exc:
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token.",
            error_code="TOKEN_INVALID",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if payload.get("type") != "refresh":
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type for refresh.",
            error_code="TOKEN_INVALID",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


def _parse_optional_uuid(raw_value: Any, *, field_name: str) -> UUID | None:
    """Parse an optional UUID claim or raise 401 when malformed."""
    if raw_value is None:
        return None
    try:
        return UUID(str(raw_value))
    except ValueError as exc:
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Bearer token contains invalid '{field_name}' claim.",
            error_code="TOKEN_INVALID",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def verify_auth_header(
    *,
    settings: Settings,
    x_api_key: str | None,
    authorization: str | None,
) -> AuthPrincipal:
    """Validate API key or JWT Bearer token when supplied, or allow anonymous when auth is off."""
    has_api_key = bool(x_api_key and x_api_key.strip())
    has_bearer_token = bool(
        authorization
        and authorization.lower().startswith("bearer ")
        and authorization[7:].strip()
    )

    if not settings.auth_enabled and not has_api_key and not has_bearer_token:
        return AuthPrincipal(subject="anonymous", method="disabled", role=UserRole.ADMIN)

    if x_api_key is not None:
        if settings.api_key and hmac.compare_digest(
            x_api_key.encode("utf-8"),
            settings.api_key.encode("utf-8"),
        ):
            return AuthPrincipal(subject="api_key_user", method="api_key", role=UserRole.ADMIN)
        if not has_bearer_token:
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid API key.",
                error_code="TOKEN_INVALID",
                headers={"WWW-Authenticate": "Bearer"},
            )

    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if not token or not settings.jwt_secret_key:
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid bearer token.",
                error_code="TOKEN_INVALID",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            payload = jwt.decode(
                token,
                settings.jwt_secret_key,
                algorithms=[settings.jwt_algorithm],
                options={"require": ["exp", "sub", "jti"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Access token has expired.",
                error_code="TOKEN_EXPIRED",
                headers={
                    "WWW-Authenticate": (
                        'Bearer error="invalid_token", error_description="token_expired"'
                    )
                },
            ) from exc
        except jwt.PyJWTError as exc:
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid bearer token.",
                error_code="TOKEN_INVALID",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

        token_type = payload.get("type", "access")
        if token_type != "access":
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh tokens cannot be used as access credentials.",
                error_code="TOKEN_INVALID",
                headers={"WWW-Authenticate": "Bearer"},
            )

        raw_subject = payload.get("sub")
        raw_jti = payload.get("jti")
        if (
            not isinstance(raw_subject, str)
            or not raw_subject.strip()
            or not isinstance(raw_jti, str)
            or not raw_jti.strip()
        ):
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Bearer token missing valid subject or jti claim.",
                error_code="TOKEN_INVALID",
                headers={"WWW-Authenticate": "Bearer"},
            )

        role_val = str(payload.get("role", UserRole.VIEWER.value)).lower()
        try:
            parsed_role = UserRole(role_val)
        except ValueError as exc:
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Bearer token contains invalid role claim.",
                error_code="TOKEN_INVALID",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

        user_id = _parse_optional_uuid(raw_subject.strip(), field_name="sub")
        session_id = _parse_optional_uuid(payload.get("sid"), field_name="sid")
        tenant_id = _parse_optional_uuid(payload.get("tenant_id"), field_name="tenant_id")
        exp_ts = payload.get("exp")
        expires_at = datetime.fromtimestamp(int(exp_ts), tz=UTC) if exp_ts is not None else None

        return AuthPrincipal(
            subject=raw_subject.strip(),
            method="jwt",
            user_id=user_id,
            role=parsed_role,
            tenant_id=tenant_id,
            jti=raw_jti.strip(),
            session_id=session_id,
            expires_at=expires_at,
        )

    raise CodedHTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing or invalid authentication credentials.",
        error_code="AUTHENTICATION_REQUIRED",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def revoke_token_in_redis(
    redis: RedisClient | None,
    *,
    jti: str | None = None,
    session_id: UUID | None = None,
    ttl_seconds: int = 86_400,
) -> None:
    """Record token JTI and session family ID in Redis revocation store."""
    if redis is None:
        return
    bounded_ttl = max(60, ttl_seconds)
    try:
        if jti:
            await redis.set(f"revoked:jti:{jti}", "1", ex=bounded_ttl)
        if session_id is not None:
            await redis.set(f"revoked:sid:{session_id}", "1", ex=bounded_ttl)
    except RedisError as exc:
        logger.warning(
            "Failed to persist token revocation in Redis",
            extra={"error": sanitize_error_message(exc)},
        )


async def is_revoked_in_redis(
    redis: RedisClient | None,
    *,
    jti: str | None = None,
    session_id: UUID | None = None,
) -> bool:
    """Return True if token JTI or session family ID has been revoked in Redis."""
    if redis is None:
        return False
    try:
        if jti and await redis.get(f"revoked:jti:{jti}") is not None:
            return True
        if session_id is not None and await redis.get(f"revoked:sid:{session_id}") is not None:
            return True
    except RedisError as exc:
        logger.warning(
            "Redis revocation lookup failed",
            extra={"error": sanitize_error_message(exc)},
        )
    return False


class RedisRateLimiter:
    """Atomic sliding-window fixed-bucket Redis rate limiter."""

    def __init__(self, redis: RedisClient, *, requests_per_minute: int) -> None:
        """Initialize with async Redis client and per-minute quota."""
        self._redis = redis
        self._limit = requests_per_minute

    async def _increment_atomically(self, redis_key: str) -> int:
        """Atomically increment key and ensure expiration via Lua or MULTI/EXEC."""
        try:
            count = await self._redis.eval(  # type: ignore[no-untyped-call]
                _RATE_LIMIT_LUA_SCRIPT,
                1,
                redis_key,
                str(_RATE_LIMIT_WINDOW_TTL_SECONDS),
            )
            return int(count)
        except ResponseError:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.incr(redis_key)
                pipe.expire(redis_key, _RATE_LIMIT_WINDOW_TTL_SECONDS, nx=True)
                results = await pipe.execute()
            return int(results[0])

    async def check_rate_limit(self, client_key: str) -> None:
        """Increment request counter for current minute and raise on quota breach."""
        current_minute = int(time.time() // 60)
        redis_key = f"ratelimit:{client_key}:{current_minute}"
        count = await self._increment_atomically(redis_key)
        if count > self._limit:
            retry_after = max(1, 60 - int(time.time() % 60))
            raise RateLimitExceededError(retry_after_seconds=retry_after)


def _parse_ip(raw_ip: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IP literal safely, stripping optional IPv6 brackets."""
    if not raw_ip:
        return None
    cleaned = raw_ip.strip().strip("[]")
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def _is_trusted_proxy(
    raw_ip: str | None,
    trusted_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    """Return True when raw_ip belongs to one of the configured trusted proxy CIDRs."""
    parsed = _parse_ip(raw_ip)
    if parsed is None:
        return False
    return any(parsed in network for network in trusted_networks)


def extract_client_identifier(
    request: Request,
    principal: AuthPrincipal,
    *,
    settings: Settings | None = None,
) -> str:
    """Determine rate-limit bucket key using trusted-proxy-verified IP or principal."""
    if principal.method != "disabled":
        return f"{principal.method}:{principal.subject}"

    peer_host = request.client.host if request.client and request.client.host else "unknown"
    trusted_entries = settings.trusted_proxy_list if settings is not None else []
    if trusted_entries:
        trusted_networks = tuple(
            ipaddress.ip_network(entry, strict=False) for entry in trusted_entries
        )
        if _is_trusted_proxy(peer_host, trusted_networks):
            forwarded = request.headers.get("X-Forwarded-For")
            if forwarded:
                hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
                for hop in reversed(hops):
                    parsed = _parse_ip(hop)
                    if parsed is not None and not _is_trusted_proxy(hop, trusted_networks):
                        return str(parsed)
                for hop in hops:
                    parsed = _parse_ip(hop)
                    if parsed is not None:
                        return str(parsed)

    return peer_host
