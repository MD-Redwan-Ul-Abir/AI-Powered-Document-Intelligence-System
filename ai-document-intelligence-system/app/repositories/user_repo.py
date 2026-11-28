"""Repositories for User accounts and rotated/revocable UserSession persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.db.models import User, UserSession
from app.repositories.exceptions import DuplicateRecordError

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


def _as_utc(dt: datetime) -> datetime:
    """Normalize naive SQLite timestamps to UTC-aware datetimes."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class UserRepository:
    """Async repository for User CRUD and active-account lookups."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def create(self, user: User) -> User:
        """Persist a new User, translating unique email violations cleanly."""
        self._session.add(user)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            await self._session.rollback()
            raise DuplicateRecordError(f"User with email '{user.email}' already exists.") from exc
        return user

    async def get_by_id(self, user_id: UUID) -> User | None:
        """Fetch a User by primary key regardless of active/deleted status."""
        stmt = select(User).where(User.id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_active_by_id(self, user_id: UUID) -> User | None:
        """Fetch a User only when active and not soft-deleted."""
        stmt = select(User).where(
            User.id == user_id,
            User.is_active.is_(True),
            User.deleted_at.is_(None),
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        """Look up a User by normalized case-insensitive email."""
        normalized = email.strip().lower()
        stmt = select(User).where(func.lower(User.email) == normalized)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def touch_last_login(self, user_id: UUID, *, logged_in_at: datetime) -> None:
        """Record the latest successful login timestamp."""
        stmt = update(User).where(User.id == user_id).values(last_login_at=logged_in_at)
        await self._session.execute(stmt)

    async def list_subordinate_ids(
        self,
        manager_id: UUID,
        *,
        tenant_id: UUID | None,
    ) -> set[UUID]:
        """Resolve direct and transitive subordinate user IDs within manager's tenant."""
        subordinates: set[UUID] = set()
        frontier: set[UUID] = {manager_id}
        visited: set[UUID] = {manager_id}

        while frontier:
            stmt = select(User.id).where(
                User.manager_id.in_(tuple(frontier)),
                User.deleted_at.is_(None),
            )
            if tenant_id is None:
                stmt = stmt.where(User.tenant_id.is_(None))
            else:
                stmt = stmt.where(User.tenant_id == tenant_id)
            child_ids = set((await self._session.execute(stmt)).scalars().all())
            next_frontier = child_ids - visited
            subordinates.update(next_frontier)
            visited.update(next_frontier)
            frontier = next_frontier
        return subordinates


class UserSessionRepository:
    """Async repository for UserSession / RefreshToken lifecycle and revocation."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def create(self, session_record: UserSession) -> UserSession:
        """Persist a new UserSession / refresh token entry."""
        self._session.add(session_record)
        await self._session.flush()
        return session_record

    async def get_by_token_hash(self, token_hash: str) -> UserSession | None:
        """Fetch a session record matching the SHA-256 refresh token digest."""
        stmt = select(UserSession).where(UserSession.token_hash == token_hash)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def has_active_session_for_family(
        self,
        token_family_id: UUID,
        *,
        now: datetime,
    ) -> bool:
        """Return True if the session family has at least one unrevoked, unexpired token."""
        stmt = select(UserSession).where(
            UserSession.token_family_id == token_family_id,
            UserSession.revoked_at.is_(None),
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        now_utc = _as_utc(now)
        return any(_as_utc(row.expires_at) > now_utc for row in rows)

    async def is_access_jti_revoked(self, access_jti: str) -> bool:
        """Return True when a stored session with this access_jti was explicitly revoked."""
        stmt = select(UserSession).where(
            UserSession.access_jti == access_jti,
            UserSession.revoked_at.is_not(None),
        )
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    async def mark_rotated_if_active(
        self,
        session_id: UUID,
        *,
        revoked_at: datetime,
        replaced_by_jti: str,
    ) -> bool:
        """Atomically mark an active refresh token row as rotated, guarding against races."""
        stmt = (
            update(UserSession)
            .where(UserSession.id == session_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=revoked_at, replaced_by_jti=replaced_by_jti)
        )
        result = await self._session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0) > 0

    async def list_by_family(self, token_family_id: UUID) -> list[UserSession]:
        """List all token rows belonging to a session family."""
        stmt = select(UserSession).where(UserSession.token_family_id == token_family_id)
        return list((await self._session.execute(stmt)).scalars().all())

    async def revoke_family(
        self,
        token_family_id: UUID,
        *,
        revoked_at: datetime,
    ) -> list[UserSession]:
        """Revoke all unrevoked tokens in a session family and return prior rows."""
        rows = await self.list_by_family(token_family_id)
        if not rows:
            return []
        stmt = (
            update(UserSession)
            .where(
                UserSession.token_family_id == token_family_id,
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        await self._session.execute(stmt)
        return rows

    async def revoke_by_access_jti(
        self,
        access_jti: str,
        *,
        revoked_at: datetime,
    ) -> list[UserSession]:
        """Revoke the session family associated with a given access token JTI."""
        stmt = select(UserSession).where(UserSession.access_jti == access_jti)
        match = (await self._session.execute(stmt)).scalar_one_or_none()
        if match is None:
            return []
        return await self.revoke_family(match.token_family_id, revoked_at=revoked_at)
