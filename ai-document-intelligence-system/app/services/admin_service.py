"""Admin service for tenant-scoped user, RBAC role, status, and security audit logs."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import status

from app.core.security import AuthPrincipal, CodedHTTPException
from app.db.models import UserRole
from app.repositories.audit_repo import SecurityAuditLogRepository
from app.repositories.exceptions import RecordNotFoundError
from app.repositories.user_repo import UserRepository
from app.schemas.api_responses import (
    AdminUserResponse,
    PaginatedResponse,
    SecurityAuditLogResponse,
)
from app.services.auth_service import AuthService

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.config import Settings
    from app.core.redis import RedisClient

logger = logging.getLogger(__name__)


def _resolve_admin_tenant_scope(
    actor: AuthPrincipal,
    *,
    requested_tenant_id: UUID | None = None,
) -> tuple[UUID | None, bool]:
    """Validate admin role and return (tenant_id, restrict_tenant) boundary."""
    if actor.role != UserRole.ADMIN:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Requires role 'admin'.",
            error_code="FORBIDDEN",
        )
    if actor.method in ("disabled", "api_key") and actor.user_id is None:
        return requested_tenant_id, requested_tenant_id is not None
    if actor.tenant_id is None:
        return requested_tenant_id, requested_tenant_id is not None
    if requested_tenant_id is not None and requested_tenant_id != actor.tenant_id:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot access users outside caller tenant boundary.",
            error_code="CROSS_TENANT_FORBIDDEN",
        )
    return actor.tenant_id, True


class AdminService:
    """Manages admin-only user RBAC assignments, account status, and immutable audit entries."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings,
        redis: RedisClient | None = None,
    ) -> None:
        """Inject DB session, application settings, and optional Redis blacklist."""
        self._session = session
        self._settings = settings
        self._redis = redis
        self._user_repo = UserRepository(session)
        self._audit_repo = SecurityAuditLogRepository(session)

    async def list_users(
        self,
        *,
        actor: AuthPrincipal,
        role: UserRole | None = None,
        is_active: bool | None = None,
        search: str | None = None,
        tenant_id: UUID | None = None,
        include_deleted: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> PaginatedResponse[AdminUserResponse]:
        """List users strictly within the caller admin's tenant boundary."""
        scoped_tenant_id, restrict_tenant = _resolve_admin_tenant_scope(
            actor,
            requested_tenant_id=tenant_id,
        )
        rows, total = await self._user_repo.list_for_admin(
            tenant_id=scoped_tenant_id,
            restrict_tenant=restrict_tenant,
            role=role,
            is_active=is_active,
            search=search,
            include_deleted=include_deleted,
            limit=limit,
            offset=offset,
        )
        return PaginatedResponse[AdminUserResponse](
            items=[AdminUserResponse.model_validate(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_user(
        self,
        *,
        actor: AuthPrincipal,
        user_id: UUID,
    ) -> AdminUserResponse:
        """Fetch a single user within the caller admin's tenant boundary."""
        scoped_tenant_id, restrict_tenant = _resolve_admin_tenant_scope(actor)
        user = await self._user_repo.get_for_admin(
            user_id,
            tenant_id=scoped_tenant_id,
            restrict_tenant=restrict_tenant,
        )
        if user is None:
            raise RecordNotFoundError(f"User {user_id} not found.")
        return AdminUserResponse.model_validate(user)

    async def update_user_role(
        self,
        *,
        actor: AuthPrincipal,
        target_user_id: UUID,
        new_role: UserRole,
        reason: str | None = None,
        ip_address: str | None = None,
    ) -> AdminUserResponse:
        """Assign or update a user's RBAC role with self-demotion guard and audit entry."""
        scoped_tenant_id, restrict_tenant = _resolve_admin_tenant_scope(actor)
        target = await self._user_repo.get_for_admin(
            target_user_id,
            tenant_id=scoped_tenant_id,
            restrict_tenant=restrict_tenant,
        )
        if target is None:
            raise RecordNotFoundError(f"User {target_user_id} not found.")

        if actor.user_id is not None and actor.user_id == target.id and new_role != UserRole.ADMIN:
            raise CodedHTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Admins cannot demote their own role.",
                error_code="SELF_DEMOTION_FORBIDDEN",
            )

        if target.role == UserRole.ADMIN.value and new_role != UserRole.ADMIN:
            remaining_admins = await self._user_repo.count_active_admins(
                tenant_id=target.tenant_id,
                restrict_tenant=restrict_tenant or target.tenant_id is None,
                exclude_user_id=target.id,
            )
            if remaining_admins == 0:
                raise CodedHTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot demote the last active admin account.",
                    error_code="LAST_ADMIN_LOCKOUT",
                )

        old_role = target.role
        updated = await self._user_repo.update_role(target.id, role=new_role)
        await self._audit_repo.append(
            action="admin.user_role_updated",
            actor=actor.subject,
            target_user_id=updated.id,
            actor_user_id=actor.user_id,
            tenant_id=updated.tenant_id,
            details={
                "target_email": updated.email,
                "old_role": old_role,
                "new_role": new_role.value,
                "changed": old_role != new_role.value,
                "reason": reason,
            },
            ip_address=ip_address,
        )
        await self._session.commit()
        return AdminUserResponse.model_validate(updated)

    async def update_user_status(
        self,
        *,
        actor: AuthPrincipal,
        target_user_id: UUID,
        is_active: bool,
        reason: str | None = None,
        ip_address: str | None = None,
    ) -> AdminUserResponse:
        """Activate or deactivate a user with self-lockout prevention, revocation, and audit."""
        scoped_tenant_id, restrict_tenant = _resolve_admin_tenant_scope(actor)
        target = await self._user_repo.get_for_admin(
            target_user_id,
            tenant_id=scoped_tenant_id,
            restrict_tenant=restrict_tenant,
        )
        if target is None:
            raise RecordNotFoundError(f"User {target_user_id} not found.")

        if actor.user_id is not None and actor.user_id == target.id and not is_active:
            raise CodedHTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Admins cannot deactivate their own account.",
                error_code="SELF_DEACTIVATION_FORBIDDEN",
            )

        if not is_active and target.role == UserRole.ADMIN.value and target.is_active:
            remaining_admins = await self._user_repo.count_active_admins(
                tenant_id=target.tenant_id,
                restrict_tenant=restrict_tenant or target.tenant_id is None,
                exclude_user_id=target.id,
            )
            if remaining_admins == 0:
                raise CodedHTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot deactivate the last active admin account.",
                    error_code="LAST_ADMIN_LOCKOUT",
                )

        old_status = target.is_active
        updated = await self._user_repo.update_status(target.id, is_active=is_active)
        sessions_revoked = 0
        if not is_active:
            auth_service = AuthService(
                session=self._session,
                settings=self._settings,
                redis=self._redis,
            )
            sessions_revoked = await auth_service.revoke_all_user_sessions(
                updated.id,
                now=datetime.now(UTC),
            )

        await self._audit_repo.append(
            action="admin.user_status_updated",
            actor=actor.subject,
            target_user_id=updated.id,
            actor_user_id=actor.user_id,
            tenant_id=updated.tenant_id,
            details={
                "target_email": updated.email,
                "old_is_active": old_status,
                "new_is_active": is_active,
                "changed": old_status != is_active,
                "sessions_revoked": sessions_revoked,
                "reason": reason,
            },
            ip_address=ip_address,
        )
        await self._session.commit()
        return AdminUserResponse.model_validate(updated)

    async def list_audit_logs(
        self,
        *,
        actor: AuthPrincipal,
        action: str | None = None,
        target_user_id: UUID | None = None,
        tenant_id: UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> PaginatedResponse[SecurityAuditLogResponse]:
        """List immutable user/admin security audit logs within caller tenant scope."""
        scoped_tenant_id, restrict_tenant = _resolve_admin_tenant_scope(
            actor,
            requested_tenant_id=tenant_id,
        )
        rows, total = await self._audit_repo.list_paginated(
            tenant_id=scoped_tenant_id,
            restrict_tenant=restrict_tenant,
            action=action,
            target_user_id=target_user_id,
            limit=limit,
            offset=offset,
        )
        return PaginatedResponse[SecurityAuditLogResponse](
            items=[SecurityAuditLogResponse.model_validate(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )
