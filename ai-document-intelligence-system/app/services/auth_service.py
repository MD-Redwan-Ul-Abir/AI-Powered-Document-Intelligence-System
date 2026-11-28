"""Authentication service handling login, rotated refresh tokens, and logout revocation."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from app.core.security import (
    AuthPrincipal,
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    hash_password,
    hash_token,
    is_revoked_in_redis,
    revoke_token_in_redis,
    verify_password,
)
from app.db.models import User, UserRole, UserSession
from app.repositories.user_repo import UserRepository, UserSessionRepository, _as_utc
from app.schemas.api_responses import TokenPairResponse, UserProfileResponse

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import Settings
    from app.core.redis import RedisClient

logger = logging.getLogger(__name__)

_DUMMY_PASSWORD_HASH = hash_password("timing-oracle-mitigation-dummy-password")


def _to_user_profile(user: User, *, auth_method: str | None = None) -> UserProfileResponse:
    """Project ORM User into a public UserProfileResponse."""
    return UserProfileResponse(
        id=user.id,
        subject=str(user.id),
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        tenant_id=user.tenant_id,
        manager_id=user.manager_id,
        is_active=user.is_active,
        auth_method=auth_method,
        last_login_at=user.last_login_at,
    )


class AuthService:
    """Manages user authentication, refresh token rotation, and session revocation."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings,
        redis: RedisClient | None = None,
    ) -> None:
        """Inject DB session, application settings, and optional Redis revocation store."""
        self._session = session
        self._settings = settings
        self._redis = redis
        self._user_repo = UserRepository(session)
        self._session_repo = UserSessionRepository(session)

    async def create_user(
        self,
        *,
        email: str,
        password: str,
        role: UserRole = UserRole.VIEWER,
        full_name: str | None = None,
        tenant_id: uuid.UUID | None = None,
        manager_id: uuid.UUID | None = None,
        is_active: bool = True,
    ) -> User:
        """Create and persist a new User with scrypt-hashed password."""
        hashed = await asyncio.to_thread(hash_password, password)
        user = User(
            email=email.strip().lower(),
            full_name=full_name,
            hashed_password=hashed,
            role=role.value,
            tenant_id=tenant_id,
            manager_id=manager_id,
            is_active=is_active,
        )
        created = await self._user_repo.create(user)
        await self._session.commit()
        return created

    async def login(
        self,
        *,
        email: str,
        password: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> TokenPairResponse:
        """Authenticate active user credentials and mint an access/refresh token pair."""
        user = await self._user_repo.get_by_email(email)
        candidate_hash = user.hashed_password if user is not None else _DUMMY_PASSWORD_HASH
        password_ok = await asyncio.to_thread(verify_password, password, candidate_hash)

        if user is None or not password_ok or not user.is_active or user.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        now = datetime.now(UTC)
        family_id = uuid.uuid4()
        pair = await self._issue_session_pair(
            user=user,
            family_id=family_id,
            now=now,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        await self._user_repo.touch_last_login(user.id, logged_in_at=now)
        await self._session.commit()
        return pair

    async def refresh(
        self,
        *,
        refresh_token: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> TokenPairResponse:
        """Rotate a refresh token, rejecting and revoking replayed/stolen token families."""
        payload = decode_refresh_token(settings=self._settings, token=refresh_token)
        token_jti = str(payload.get("jti", "")).strip()
        try:
            family_id = uuid.UUID(str(payload.get("sid")))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh session identifier.",
            ) from exc

        now = datetime.now(UTC)
        session_row = await self._session_repo.get_by_token_hash(hash_token(refresh_token))
        if session_row is None or session_row.jti != token_jti:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or unrecognized refresh token.",
            )

        if session_row.revoked_at is not None:
            if session_row.replaced_by_jti is not None:
                await self._revoke_family_everywhere(session_row.token_family_id, now=now)
                await self._session.commit()
                logger.warning(
                    "Detected refresh token reuse; revoked entire token family",
                    extra={
                        "user_id": str(session_row.user_id),
                        "session_family_id": str(session_row.token_family_id),
                    },
                )
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token reuse detected; session revoked.",
                )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has been revoked.",
            )

        if await is_revoked_in_redis(self._redis, jti=token_jti, session_id=family_id):
            await self._revoke_family_everywhere(session_row.token_family_id, now=now)
            await self._session.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has been revoked.",
            )

        if _as_utc(session_row.expires_at) <= now:
            await self._revoke_family_everywhere(session_row.token_family_id, now=now)
            await self._session.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has expired.",
            )

        user = await self._user_repo.get_active_by_id(session_row.user_id)
        if user is None:
            await self._revoke_family_everywhere(session_row.token_family_id, now=now)
            await self._session.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account is inactive or deleted.",
            )

        new_refresh_jti = uuid.uuid4().hex
        rotated = await self._session_repo.mark_rotated_if_active(
            session_row.id,
            revoked_at=now,
            replaced_by_jti=new_refresh_jti,
        )
        if not rotated:
            await self._revoke_family_everywhere(session_row.token_family_id, now=now)
            await self._session.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token reuse detected; session revoked.",
            )

        # Blacklist the consumed refresh token JTI and old access JTI in Redis
        remaining_refresh_ttl = max(
            60,
            int((_as_utc(session_row.expires_at) - now).total_seconds()),
        )
        await revoke_token_in_redis(
            self._redis,
            jti=session_row.jti,
            ttl_seconds=remaining_refresh_ttl,
        )
        if session_row.access_jti:
            await revoke_token_in_redis(
                self._redis,
                jti=session_row.access_jti,
                ttl_seconds=self._settings.jwt_access_token_expire_minutes * 60,
            )

        pair = await self._issue_session_pair(
            user=user,
            family_id=session_row.token_family_id,
            now=now,
            refresh_jti=new_refresh_jti,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        await self._session.commit()
        return pair

    async def logout(
        self,
        *,
        principal: AuthPrincipal,
        refresh_token: str | None = None,
    ) -> None:
        """Revoke the caller's active access token JTI, DB session family, and refresh token."""
        now = datetime.now(UTC)

        if principal.jti:
            access_ttl = (
                max(60, int((_as_utc(principal.expires_at) - now).total_seconds()))
                if principal.expires_at is not None
                else self._settings.jwt_access_token_expire_minutes * 60
            )
            await revoke_token_in_redis(
                self._redis,
                jti=principal.jti,
                ttl_seconds=access_ttl,
            )
            by_access = await self._session_repo.revoke_by_access_jti(
                principal.jti,
                revoked_at=now,
            )
            for row in by_access:
                await self._blacklist_session_row(row, now=now)

        if principal.session_id is not None:
            await self._revoke_family_everywhere(principal.session_id, now=now)

        if refresh_token:
            session_row = await self._session_repo.get_by_token_hash(hash_token(refresh_token))
            if session_row is not None and (
                principal.role == UserRole.ADMIN or session_row.user_id == principal.user_id
            ):
                await self._revoke_family_everywhere(session_row.token_family_id, now=now)

        await self._session.commit()

    async def get_profile(self, *, principal: AuthPrincipal) -> UserProfileResponse:
        """Return authoritative profile for authenticated caller."""
        if principal.user_id is not None:
            user = await self._user_repo.get_active_by_id(principal.user_id)
            if user is not None:
                return _to_user_profile(user, auth_method=principal.method)
        return UserProfileResponse(
            id=principal.user_id,
            subject=principal.subject,
            email=principal.email,
            role=principal.role.value,
            tenant_id=principal.tenant_id,
            manager_id=principal.manager_id,
            is_active=True,
            auth_method=principal.method,
        )

    async def _issue_session_pair(
        self,
        *,
        user: User,
        family_id: uuid.UUID,
        now: datetime,
        refresh_jti: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> TokenPairResponse:
        """Mint JWT access + refresh tokens and persist a UserSession row."""
        role = UserRole(user.role)
        access_token, access_jti, _ = create_access_token(
            settings=self._settings,
            user_id=user.id,
            role=role,
            session_id=family_id,
            tenant_id=user.tenant_id,
        )
        refresh_token, minted_refresh_jti, refresh_exp = create_refresh_token(
            settings=self._settings,
            user_id=user.id,
            session_family_id=family_id,
            jti=refresh_jti,
        )
        await self._session_repo.create(
            UserSession(
                user_id=user.id,
                token_family_id=family_id,
                jti=minted_refresh_jti,
                access_jti=access_jti,
                token_hash=hash_token(refresh_token),
                expires_at=refresh_exp,
                ip_address=ip_address[:64] if ip_address else None,
                user_agent=user_agent[:512] if user_agent else None,
            )
        )
        return TokenPairResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            token_type="bearer",
            expires_in=self._settings.jwt_access_token_expire_minutes * 60,
            session_id=family_id,
            user=_to_user_profile(user, auth_method="jwt"),
        )

    async def _revoke_family_everywhere(self, family_id: uuid.UUID, *, now: datetime) -> None:
        """Revoke all tokens in a session family in both DB and Redis."""
        rows = await self._session_repo.revoke_family(family_id, revoked_at=now)
        ttl_seconds = self._settings.jwt_refresh_token_expire_days * 86_400
        await revoke_token_in_redis(self._redis, session_id=family_id, ttl_seconds=ttl_seconds)
        for row in rows:
            await self._blacklist_session_row(row, now=now)

    async def _blacklist_session_row(self, row: UserSession, *, now: datetime) -> None:
        """Write refresh and access JTIs from a UserSession row into Redis blacklist."""
        refresh_ttl = max(60, int((_as_utc(row.expires_at) - now).total_seconds()))
        await revoke_token_in_redis(
            self._redis,
            jti=row.jti,
            session_id=row.token_family_id,
            ttl_seconds=refresh_ttl,
        )
        if row.access_jti:
            await revoke_token_in_redis(
                self._redis,
                jti=row.access_jti,
                ttl_seconds=self._settings.jwt_access_token_expire_minutes * 60,
            )
