"""Repository for immutable processing and manual correction audit logs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import AuditLog, SecurityAuditLog

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


class AuditLogRepository:
    """Async repository for immutable AuditLog creation and scoped lookup."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def append(
        self,
        *,
        document_id: UUID,
        stage: str,
        action: str,
        actor: str = "system",
        extraction_id: UUID | None = None,
        owner_id: UUID | None = None,
        tenant_id: UUID | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Append a new immutable AuditLog entry preserving ownership/tenant metadata."""
        entry = AuditLog(
            document_id=document_id,
            extraction_id=extraction_id,
            owner_id=owner_id,
            tenant_id=tenant_id,
            stage=stage,
            action=action,
            actor=actor,
            details=details or {},
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list_by_document(
        self,
        document_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> list[AuditLog]:
        """Return chronological audit trail entries for a document within access scope."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            select(AuditLog)
            .where(AuditLog.document_id == document_id, *eff.scope_filters(AuditLog))
            .order_by(AuditLog.created_at.desc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_by_extraction(
        self,
        extraction_id: UUID,
        *,
        scope: AccessScope | None = None,
    ) -> list[AuditLog]:
        """Return audit trail entries associated with an extraction record within scope."""
        eff = scope or build_unrestricted_scope()
        stmt = (
            select(AuditLog)
            .where(AuditLog.extraction_id == extraction_id, *eff.scope_filters(AuditLog))
            .order_by(AuditLog.created_at.desc())
        )
        return list((await self._session.execute(stmt)).scalars().all())


class SecurityAuditLogRepository:
    """Async repository for immutable admin/RBAC and password-reset audit logs."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind repository to an async SQLAlchemy session."""
        self._session = session

    async def append(
        self,
        *,
        action: str,
        actor: str = "system",
        target_user_id: UUID | None = None,
        actor_user_id: UUID | None = None,
        tenant_id: UUID | None = None,
        details: dict[str, Any] | None = None,
        ip_address: str | None = None,
    ) -> SecurityAuditLog:
        """Append an immutable security/admin audit record."""
        entry = SecurityAuditLog(
            target_user_id=target_user_id,
            actor_user_id=actor_user_id,
            actor=actor,
            tenant_id=tenant_id,
            action=action,
            details=details or {},
            ip_address=ip_address[:64] if ip_address else None,
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list_paginated(
        self,
        *,
        tenant_id: UUID | None,
        restrict_tenant: bool,
        action: str | None = None,
        target_user_id: UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[SecurityAuditLog], int]:
        """List immutable security audit entries scoped to admin tenant boundary."""
        filters: list[Any] = []
        if restrict_tenant:
            if tenant_id is None:
                filters.append(SecurityAuditLog.tenant_id.is_(None))
            else:
                filters.append(SecurityAuditLog.tenant_id == tenant_id)
        if action:
            filters.append(SecurityAuditLog.action == action.strip())
        if target_user_id is not None:
            filters.append(SecurityAuditLog.target_user_id == target_user_id)

        count_stmt = select(func.count(SecurityAuditLog.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        stmt = (
            select(SecurityAuditLog)
            .where(*filters)
            .order_by(SecurityAuditLog.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total
