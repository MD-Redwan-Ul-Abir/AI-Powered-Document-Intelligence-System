"""Authentication service handling login, rotated refresh tokens, and logout revocation."""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from fastapi import status

from app.core.security import (
    AuthPrincipal,
    CodedHTTPException,
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    hash_password,
    hash_token,
    is_revoked_in_redis,
    revoke_token_in_redis,
    verify_password,
)
from app.db.models import PasswordResetToken, User, UserRole, UserSession
from app.repositories.audit_repo import SecurityAuditLogRepository
from app.repositories.exceptions import DuplicateRecordError
from app.repositories.user_repo import (
    PasswordResetTokenRepository,
    UserRepository,
    UserSessionRepository,
    _as_utc,
)
from app.schemas.api_responses import (
    ForgotPasswordResponse,
    ResetPasswordResponse,
    TokenPairResponse,
    UserProfileResponse,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import Settings
    from app.core.redis import RedisClient

logger = logging.getLogger(__name__)

_DUMMY_PASSWORD_HASH = hash_password("timing-oracle-mitigation-dummy-password")
_FORGOT_PASSWORD_MESSAGE = (
    "If an account matching that email exists and is active, "
    "password reset instructions have been issued."
)


class PasswordResetNotifier(Protocol):
    """Delivery hook invoked when a valid user requests a password reset token."""

    async def send_password_reset(
        self,
        *,
        email: str,
        reset_token: str,
        expires_in_minutes: int,
    ) -> None:
        """Deliver or enqueue a password reset token out-of-band."""


class NoopPasswordResetNotifier:
    """Default reset notifier logging issuance metadata without leaking raw tokens."""

    async def send_password_reset(
        self,
        *,
        email: str,
        reset_token: str,
        expires_in_minutes: int,
    ) -> None:
        """Record sanitized issuance event without exposing secret reset material."""
        del email, reset_token
        logger.info(
            "Password reset token issued",
            extra={"expires_in_minutes": expires_in_minutes},
        )


def _generate_registration_id() -> str:
    """Create a readable unique registration identifier for new user signups."""
    return f"REG-{uuid.uuid4().hex[:10].upper()}"


def _to_user_profile(user: User, *, auth_method: str | None = None) -> UserProfileResponse:
    """Project ORM User into a public UserProfileResponse."""
    return UserProfileResponse(
        id=user.id,
        registration_id=user.registration_id,
        subject=str(user.id),
        email=user.email,
        phone_number=user.phone_number,
        full_name=user.full_name,
        role=user.role,
        tenant_id=user.tenant_id,
        manager_id=user.manager_id,
        is_active=user.is_active,
        is_email_verified=user.is_email_verified,
        auth_method=auth_method,
        last_login_at=user.last_login_at,
    )


class AuthService:
    """Manages user registration, authentication, token rotation, and session revocation."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings,
        redis: RedisClient | None = None,
        reset_notifier: PasswordResetNotifier | None = None,
    ) -> None:
        """Inject DB session, application settings, Redis store, and optional reset notifier."""
        self._session = session
        self._settings = settings
        self._redis = redis
        self._reset_notifier: PasswordResetNotifier = reset_notifier or NoopPasswordResetNotifier()
        self._user_repo = UserRepository(session)
        self._session_repo = UserSessionRepository(session)
        self._reset_repo = PasswordResetTokenRepository(session)
        self._sec_audit_repo = SecurityAuditLogRepository(session)

    async def create_user(
        self,
        *,
        email: str,
        password: str,
        role: UserRole = UserRole.VIEWER,
        full_name: str | None = None,
        phone_number: str | None = None,
        registration_id: str | None = None,
        is_email_verified: bool = False,
        tenant_id: uuid.UUID | None = None,
        manager_id: uuid.UUID | None = None,
        is_active: bool = True,
    ) -> User:
        """Create and persist a new User with scrypt-hashed password."""
        hashed = await asyncio.to_thread(hash_password, password)
        user = User(
            registration_id=registration_id or _generate_registration_id(),
            email=email.strip().lower(),
            phone_number=phone_number,
            full_name=full_name,
            hashed_password=hashed,
            role=role.value,
            tenant_id=tenant_id,
            manager_id=manager_id,
            is_active=is_active,
            is_email_verified=is_email_verified,
        )
        created = await self._user_repo.create(user)
        await self._session.commit()
        return created

    async def register(
        self,
        *,
        full_name: str,
        email: str,
        phone_number: str,
        password: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> TokenPairResponse:
        """Register a new standard operator account without email verification and issue tokens."""
        normalized_email = email.strip().lower()
        if await self._user_repo.get_by_email(normalized_email) is not None:
            raise DuplicateRecordError("An account with this email already exists.")
        if await self._user_repo.get_by_phone_number(phone_number) is not None:
            raise DuplicateRecordError("An account with this phone number already exists.")

        hashed = await asyncio.to_thread(hash_password, password)
        now = datetime.now(UTC)
        user = User(
            registration_id=_generate_registration_id(),
            email=normalized_email,
            phone_number=phone_number,
            full_name=full_name.strip(),
            hashed_password=hashed,
            role=UserRole.OPERATOR.value,
            is_active=True,
            is_email_verified=False,
            last_login_at=now,
        )
        created = await self._user_repo.create(user)
        family_id = uuid.uuid4()
        pair = await self._issue_session_pair(
            user=created,
            family_id=family_id,
            now=now,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        await self._session.commit()
        return pair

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
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
                error_code="INVALID_CREDENTIALS",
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
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh session identifier.",
                error_code="TOKEN_INVALID",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

        now = datetime.now(UTC)
        session_row = await self._session_repo.get_by_token_hash(hash_token(refresh_token))
        if session_row is None or session_row.jti != token_jti:
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or unrecognized refresh token.",
                error_code="TOKEN_INVALID",
                headers={"WWW-Authenticate": "Bearer"},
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
                raise CodedHTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token reuse detected; session revoked.",
                    error_code="TOKEN_REVOKED",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has been revoked.",
                error_code="TOKEN_REVOKED",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if await is_revoked_in_redis(self._redis, jti=token_jti, session_id=family_id):
            await self._revoke_family_everywhere(session_row.token_family_id, now=now)
            await self._session.commit()
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has been revoked.",
                error_code="TOKEN_REVOKED",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if _as_utc(session_row.expires_at) <= now:
            await self._revoke_family_everywhere(session_row.token_family_id, now=now)
            await self._session.commit()
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has expired.",
                error_code="TOKEN_EXPIRED",
                headers={"WWW-Authenticate": "Bearer"},
            )

        user = await self._user_repo.get_active_by_id(session_row.user_id)
        if user is None:
            await self._revoke_family_everywhere(session_row.token_family_id, now=now)
            await self._session.commit()
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account is inactive or deleted.",
                error_code="TOKEN_REVOKED",
                headers={"WWW-Authenticate": "Bearer"},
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
            raise CodedHTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token reuse detected; session revoked.",
                error_code="TOKEN_REVOKED",
                headers={"WWW-Authenticate": "Bearer"},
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

    async def request_password_reset(
        self,
        *,
        email: str,
        ip_address: str | None = None,
    ) -> ForgotPasswordResponse:
        """Issue a time-limited single-use reset token with non-enumerating output."""
        expires_minutes = self._settings.password_reset_expire_minutes
        user = await self._user_repo.get_by_email(email)
        debug_token: str | None = None

        if user is not None and user.is_active and user.deleted_at is None:
            now = datetime.now(UTC)
            await self._reset_repo.invalidate_open_for_user(user.id, invalidated_at=now)
            raw_token = secrets.token_urlsafe(32)
            await self._reset_repo.create(
                PasswordResetToken(
                    user_id=user.id,
                    token_hash=hash_token(raw_token),
                    expires_at=now + timedelta(minutes=expires_minutes),
                    requested_ip=ip_address[:64] if ip_address else None,
                )
            )
            await self._sec_audit_repo.append(
                action="auth.password_reset_requested",
                actor=str(user.id),
                target_user_id=user.id,
                actor_user_id=user.id,
                tenant_id=user.tenant_id,
                details={"expires_in_minutes": expires_minutes},
                ip_address=ip_address,
            )
            await self._session.commit()
            await self._reset_notifier.send_password_reset(
                email=user.email,
                reset_token=raw_token,
                expires_in_minutes=expires_minutes,
            )
            if (
                self._settings.password_reset_expose_dev_token
                and not self._settings.is_production
            ):
                debug_token = raw_token

        return ForgotPasswordResponse(
            accepted=True,
            message=_FORGOT_PASSWORD_MESSAGE,
            expires_in_minutes=expires_minutes,
            debug_reset_token=debug_token,
        )

    async def reset_password(
        self,
        *,
        token: str,
        new_password: str,
        ip_address: str | None = None,
    ) -> ResetPasswordResponse:
        """Validate and consume a reset token, update password, and revoke all sessions."""
        now = datetime.now(UTC)
        token_record = await self._reset_repo.get_by_token_hash(hash_token(token))
        if (
            token_record is None
            or token_record.used_at is not None
            or token_record.invalidated_at is not None
        ):
            raise CodedHTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or already used password reset token.",
                error_code="RESET_TOKEN_INVALID",
            )

        if _as_utc(token_record.expires_at) <= now:
            raise CodedHTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password reset token has expired.",
                error_code="RESET_TOKEN_EXPIRED",
            )

        user = await self._user_repo.get_active_by_id(token_record.user_id)
        if user is None:
            raise CodedHTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User account is inactive or no longer exists.",
                error_code="RESET_TOKEN_INVALID",
            )

        consumed = await self._reset_repo.consume_if_valid(token_record.id, now=now)
        if not consumed:
            raise CodedHTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or already used password reset token.",
                error_code="RESET_TOKEN_INVALID",
            )

        await self._reset_repo.invalidate_open_for_user(user.id, invalidated_at=now)
        hashed = await asyncio.to_thread(hash_password, new_password)
        await self._user_repo.update_password_hash(user.id, hashed_password=hashed)
        sessions_revoked = await self.revoke_all_user_sessions(user.id, now=now)
        await self._sec_audit_repo.append(
            action="auth.password_reset_completed",
            actor=str(user.id),
            target_user_id=user.id,
            actor_user_id=user.id,
            tenant_id=user.tenant_id,
            details={"sessions_revoked": sessions_revoked},
            ip_address=ip_address,
        )
        await self._session.commit()
        return ResetPasswordResponse(
            reset=True,
            sessions_revoked=sessions_revoked,
            message="Password has been reset and existing sessions revoked.",
        )

    async def revoke_all_user_sessions(self, user_id: uuid.UUID, *, now: datetime) -> int:
        """Revoke all active session families and access/refresh JTIs for user_id."""
        revoked_rows = await self._session_repo.revoke_all_for_user(user_id, revoked_at=now)
        ttl_seconds = self._settings.jwt_refresh_token_expire_days * 86_400
        seen_families: set[uuid.UUID] = set()
        for row in revoked_rows:
            if row.token_family_id not in seen_families:
                seen_families.add(row.token_family_id)
                await revoke_token_in_redis(
                    self._redis,
                    session_id=row.token_family_id,
                    ttl_seconds=ttl_seconds,
                )
            await self._blacklist_session_row(row, now=now)
        return len(revoked_rows)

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
