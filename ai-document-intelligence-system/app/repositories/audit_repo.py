"""Repository for immutable processing and manual correction audit logs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.core.security import AccessScope, build_unrestricted_scope
from app.db.models import AuditLog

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
