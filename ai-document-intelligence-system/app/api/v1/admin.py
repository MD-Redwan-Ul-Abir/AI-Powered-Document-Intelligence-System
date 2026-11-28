"""Admin-only REST endpoints for tenant-scoped user, RBAC role, status, and audit management."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.dependencies import get_admin_service, require_roles
from app.core.security import AuthPrincipal
from app.db.models import UserRole
from app.schemas.api_requests import AdminUpdateRoleRequest, AdminUpdateStatusRequest
from app.schemas.api_responses import (
    AdminUserResponse,
    PaginatedResponse,
    SecurityAuditLogResponse,
)
from app.services.admin_service import AdminService

router = APIRouter()


@router.get("/users", response_model=PaginatedResponse[AdminUserResponse])
async def list_admin_users(
    role: Annotated[UserRole | None, Query()] = None,
    is_active: Annotated[bool | None, Query()] = None,
    search: Annotated[str | None, Query(max_length=128)] = None,
    tenant_id: Annotated[UUID | None, Query()] = None,
    include_deleted: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    principal: AuthPrincipal = Depends(require_roles(UserRole.ADMIN)),  # noqa: B008
    admin_service: AdminService = Depends(get_admin_service),  # noqa: B008
) -> PaginatedResponse[AdminUserResponse]:
    """List users strictly within the caller admin's tenant boundary."""
    return await admin_service.list_users(
        actor=principal,
        role=role,
        is_active=is_active,
        search=search,
        tenant_id=tenant_id,
        include_deleted=include_deleted,
        limit=limit,
        offset=offset,
    )


@router.get("/users/{user_id}", response_model=AdminUserResponse)
async def get_admin_user(
    user_id: UUID,
    principal: AuthPrincipal = Depends(require_roles(UserRole.ADMIN)),  # noqa: B008
    admin_service: AdminService = Depends(get_admin_service),  # noqa: B008
) -> AdminUserResponse:
    """Return user metadata within the caller admin's tenant boundary."""
    return await admin_service.get_user(actor=principal, user_id=user_id)


@router.patch("/users/{user_id}/role", response_model=AdminUserResponse)
async def update_user_role(
    user_id: UUID,
    payload: AdminUpdateRoleRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_roles(UserRole.ADMIN)),  # noqa: B008
    admin_service: AdminService = Depends(get_admin_service),  # noqa: B008
) -> AdminUserResponse:
    """Update a user's RBAC role, preventing self-demotion and writing an immutable audit log."""
    ip_address = request.client.host if request.client else None
    return await admin_service.update_user_role(
        actor=principal,
        target_user_id=user_id,
        new_role=payload.role,
        reason=payload.reason,
        ip_address=ip_address,
    )


@router.patch("/users/{user_id}/status", response_model=AdminUserResponse)
async def update_user_status(
    user_id: UUID,
    payload: AdminUpdateStatusRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_roles(UserRole.ADMIN)),  # noqa: B008
    admin_service: AdminService = Depends(get_admin_service),  # noqa: B008
) -> AdminUserResponse:
    """Activate or deactivate a user account, revoking sessions and recording an audit log."""
    ip_address = request.client.host if request.client else None
    return await admin_service.update_user_status(
        actor=principal,
        target_user_id=user_id,
        is_active=payload.is_active,
        reason=payload.reason,
        ip_address=ip_address,
    )


@router.get("/audit-logs", response_model=PaginatedResponse[SecurityAuditLogResponse])
async def list_security_audit_logs(
    action: Annotated[str | None, Query(max_length=64)] = None,
    target_user_id: Annotated[UUID | None, Query()] = None,
    tenant_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    principal: AuthPrincipal = Depends(require_roles(UserRole.ADMIN)),  # noqa: B008
    admin_service: AdminService = Depends(get_admin_service),  # noqa: B008
) -> PaginatedResponse[SecurityAuditLogResponse]:
    """List immutable admin/RBAC and password-reset security audit entries in caller scope."""
    return await admin_service.list_audit_logs(
        actor=principal,
        action=action,
        target_user_id=target_user_id,
        tenant_id=tenant_id,
        limit=limit,
        offset=offset,
    )
