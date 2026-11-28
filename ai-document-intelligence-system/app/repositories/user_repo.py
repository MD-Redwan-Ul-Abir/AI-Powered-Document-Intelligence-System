"""Repositories for User accounts and rotated/revocable UserSession persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.security import escape_ilike_pattern
from app.db.models import PasswordResetToken, User, UserRole, UserSession
from app.repositories.exceptions import DuplicateRecordError, RecordNotFoundError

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
        """Persist a new User, translating unique email/phone violations cleanly."""
        self._session.add(user)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            await self._session.rollback()
            raise DuplicateRecordError(
                "An account with this email or phone number already exists."
            ) from exc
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

    async def get_by_phone_number(self, phone_number: str) -> User | None:
        """Look up a User by normalized phone number."""
        stmt = select(User).where(User.phone_number == phone_number)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def touch_last_login(self, user_id: UUID, *, logged_in_at: datetime) -> None:
        """Record the latest successful login timestamp."""
        stmt = update(User).where(User.id == user_id).values(last_login_at=logged_in_at)
        await self._session.execute(stmt)

    async def update_password_hash(self, user_id: UUID, *, hashed_password: str) -> None:
        """Persist a new hashed password for an active user."""
        stmt = (
            update(User)
            .where(User.id == user_id, User.deleted_at.is_(None))
            .values(hashed_password=hashed_password)
        )
        result = await self._session.execute(stmt)
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            raise RecordNotFoundError(f"User {user_id} not found.")

    @staticmethod
    def _admin_tenant_predicates(*, tenant_id: UUID | None, restrict_tenant: bool) -> list[Any]:
        """Build SQLAlchemy predicates isolating tenant-scoped admins from other tenants."""
        if not restrict_tenant:
            return []
        if tenant_id is None:
            return [User.tenant_id.is_(None)]
        return [User.tenant_id == tenant_id]

    async def get_for_admin(
        self,
        user_id: UUID,
        *,
        tenant_id: UUID | None,
        restrict_tenant: bool,
        include_deleted: bool = False,
    ) -> User | None:
        """Fetch a target user strictly within caller's admin tenant boundary."""
        filters: list[Any] = [
            User.id == user_id,
            *self._admin_tenant_predicates(tenant_id=tenant_id, restrict_tenant=restrict_tenant),
        ]
        if not include_deleted:
            filters.append(User.deleted_at.is_(None))
        stmt = select(User).where(*filters)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_for_admin(
        self,
        *,
        tenant_id: UUID | None,
        restrict_tenant: bool,
        role: UserRole | None = None,
        is_active: bool | None = None,
        search: str | None = None,
        include_deleted: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[User], int]:
        """List users within admin tenant scope with optional role, active, and search filters."""
        filters: list[Any] = self._admin_tenant_predicates(
            tenant_id=tenant_id,
            restrict_tenant=restrict_tenant,
        )
        if not include_deleted:
            filters.append(User.deleted_at.is_(None))
        if role is not None:
            filters.append(User.role == role.value)
        if is_active is not None:
            filters.append(User.is_active.is_(is_active))
        if search:
            pattern = f"%{escape_ilike_pattern(search.strip())}%"
            filters.append(
                or_(
                    User.email.ilike(pattern, escape="\\"),
                    User.full_name.ilike(pattern, escape="\\"),
                    User.registration_id.ilike(pattern, escape="\\"),
                )
            )

        count_stmt = select(func.count(User.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        stmt = (
            select(User)
            .where(*filters)
            .order_by(User.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total

    async def count_active_admins(
        self,
        *,
        tenant_id: UUID | None,
        restrict_tenant: bool,
        exclude_user_id: UUID | None = None,
    ) -> int:
        """Count remaining active non-deleted admins within the specified tenant boundary."""
        filters: list[Any] = [
            User.role == UserRole.ADMIN.value,
            User.is_active.is_(True),
            User.deleted_at.is_(None),
            *self._admin_tenant_predicates(tenant_id=tenant_id, restrict_tenant=restrict_tenant),
        ]
        if exclude_user_id is not None:
            filters.append(User.id != exclude_user_id)
        stmt = select(func.count(User.id)).where(*filters)
        return int((await self._session.execute(stmt)).scalar_one())

    async def update_role(self, user_id: UUID, *, role: UserRole) -> User:
        """Persist a new RBAC role on an active/non-deleted user and return refreshed row."""
        stmt = (
            update(User)
            .where(User.id == user_id, User.deleted_at.is_(None))
            .values(role=role.value)
        )
        result = await self._session.execute(stmt)
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            raise RecordNotFoundError(f"User {user_id} not found.")
        refreshed = await self.get_by_id(user_id)
        assert refreshed is not None
        await self._session.refresh(refreshed)
        return refreshed

    async def update_status(self, user_id: UUID, *, is_active: bool) -> User:
        """Activate or deactivate a non-deleted user account and return refreshed row."""
        stmt = (
            update(User)
            .where(User.id == user_id, User.deleted_at.is_(None))
            .values(is_active=is_active)
        )
        result = await self._session.execute(stmt)
        if int(getattr(result, "rowcount", 0) or 0) == 0:
            raise RecordNotFoundError(f"User {user_id} not found.")
        refreshed = await self.get_by_id(user_id)
        assert refreshed is not None
        await self._session.refresh(refreshed)
        return refreshed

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
        return (await self.get_family_status(token_family_id, now=now)) == "active"

    async def get_family_status(
        self,
        token_family_id: UUID,
        *,
        now: datetime,
    ) -> str:
        """Classify a session family as 'active', 'expired', or 'revoked'."""
        rows = await self.list_by_family(token_family_id)
        if not rows:
            return "revoked"
        now_utc = _as_utc(now)
        unrevoked = [row for row in rows if row.revoked_at is None]
        if not unrevoked:
            return "revoked"
        if any(_as_utc(row.expires_at) > now_utc for row in unrevoked):
            return "active"
        return "expired"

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

    async def revoke_all_for_user(
        self,
        user_id: UUID,
        *,
        revoked_at: datetime,
    ) -> list[UserSession]:
        """Revoke every active/unrevoked session belonging to user_id and return prior rows."""
        stmt = select(UserSession).where(
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
        )
        active_rows = list((await self._session.execute(stmt)).scalars().all())
        if not active_rows:
            return []
        upd = (
            update(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        await self._session.execute(upd)
        return active_rows


class PasswordResetTokenRepository:
    """Async repository for time-limited single-use hashed password reset tokens."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def create(self, token_record: PasswordResetToken) -> PasswordResetToken:
        """Persist a new hashed password reset token."""
        self._session.add(token_record)
        await self._session.flush()
        return token_record

    async def get_by_token_hash(self, token_hash: str) -> PasswordResetToken | None:
        """Look up a password reset record by SHA-256 hex digest."""
        stmt = select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def invalidate_open_for_user(
        self,
        user_id: UUID,
        *,
        invalidated_at: datetime,
    ) -> None:
        """Invalidate any previously issued unused reset tokens for user_id."""
        stmt = (
            update(PasswordResetToken)
            .where(
                PasswordResetToken.user_id == user_id,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.invalidated_at.is_(None),
            )
            .values(invalidated_at=invalidated_at)
            .execution_options(synchronize_session=False)
        )
        await self._session.execute(stmt)

    async def consume_if_valid(
        self,
        token_id: UUID,
        *,
        now: datetime,
    ) -> bool:
        """Atomically consume a single-use reset token when unused, un-invalidated, and fresh."""
        stmt = (
            update(PasswordResetToken)
            .where(
                PasswordResetToken.id == token_id,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.invalidated_at.is_(None),
                PasswordResetToken.expires_at > now,
            )
            .values(used_at=now)
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0) > 0
