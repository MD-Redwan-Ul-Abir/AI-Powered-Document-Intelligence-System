"""Thin REST endpoints for login, token rotation, logout, and caller profile."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.dependencies import (
    enforce_public_rate_limit,
    enforce_rate_limit,
    get_auth_service,
)
from app.core.security import AuthPrincipal
from app.schemas.api_requests import LoginRequest, LogoutRequest, RefreshTokenRequest
from app.schemas.api_responses import (
    LogoutResponse,
    TokenPairResponse,
    UserProfileResponse,
)
from app.services.auth_service import AuthService

router = APIRouter()


@router.post("/login", response_model=TokenPairResponse)
async def login(
    request: Request,
    payload: LoginRequest,
    _rl: None = Depends(enforce_public_rate_limit),
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> TokenPairResponse:
    """Authenticate email/password credentials and return access + refresh tokens."""
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("User-Agent")
    return await auth_service.login(
        email=payload.email,
        password=payload.password,
        ip_address=ip_address,
        user_agent=user_agent,
    )


@router.post("/refresh", response_model=TokenPairResponse)
async def refresh_session(
    request: Request,
    payload: RefreshTokenRequest,
    _rl: None = Depends(enforce_public_rate_limit),
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> TokenPairResponse:
    """Rotate refresh token and issue a fresh access + refresh token pair."""
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("User-Agent")
    return await auth_service.refresh(
        refresh_token=payload.refresh_token,
        ip_address=ip_address,
        user_agent=user_agent,
    )


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    payload: LogoutRequest | None = None,
    principal: AuthPrincipal = Depends(enforce_rate_limit),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> LogoutResponse:
    """Revoke caller's active session, access token JTI, and optional refresh token."""
    await auth_service.logout(
        principal=principal,
        refresh_token=payload.refresh_token if payload else None,
    )
    return LogoutResponse(revoked=True, message="Session revoked.")


@router.get("/me", response_model=UserProfileResponse)
async def get_current_user_profile(
    principal: AuthPrincipal = Depends(enforce_rate_limit),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> UserProfileResponse:
    """Return authenticated caller profile and role metadata."""
    return await auth_service.get_profile(principal=principal)
