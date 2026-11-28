"""Thin REST endpoints and HTML page for registration, login, rotation, logout, and profile."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import HTMLResponse

from app.api.dependencies import (
    enforce_public_rate_limit,
    enforce_rate_limit,
    get_auth_service,
)
from app.core.security import AuthPrincipal
from app.schemas.api_requests import (
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
)
from app.schemas.api_responses import (
    ForgotPasswordResponse,
    LogoutResponse,
    ResetPasswordResponse,
    TokenPairResponse,
    UserProfileResponse,
)
from app.services.auth_service import AuthService

router = APIRouter()

_REGISTER_TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "templates" / "register.html"


@lru_cache(maxsize=1)
def load_register_page_html() -> str:
    """Load the static registration HTML page template."""
    return _REGISTER_TEMPLATE_PATH.read_text(encoding="utf-8")


@router.get("/register", response_class=HTMLResponse, include_in_schema=False)
async def registration_page() -> HTMLResponse:
    """Render the self-service registration HTML page under Authentication."""
    return HTMLResponse(
        content=load_register_page_html(),
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/register",
    response_model=TokenPairResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    request: Request,
    payload: RegisterRequest,
    _rl: None = Depends(enforce_public_rate_limit),
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> TokenPairResponse:
    """Register a user with email, phone number, name, and password without email check."""
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("User-Agent")
    return await auth_service.register(
        full_name=payload.full_name,
        email=payload.email,
        phone_number=payload.phone_number,
        password=payload.password,
        ip_address=ip_address,
        user_agent=user_agent,
    )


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


@router.post("/forgot-password", response_model=ForgotPasswordResponse)
async def forgot_password(
    request: Request,
    payload: ForgotPasswordRequest,
    _rl: None = Depends(enforce_public_rate_limit),
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> ForgotPasswordResponse:
    """Initiate a non-enumerating time-limited password reset token request."""
    ip_address = request.client.host if request.client else None
    return await auth_service.request_password_reset(
        email=payload.email,
        ip_address=ip_address,
    )


@router.post("/reset-password", response_model=ResetPasswordResponse)
async def reset_password(
    request: Request,
    payload: ResetPasswordRequest,
    _rl: None = Depends(enforce_public_rate_limit),
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> ResetPasswordResponse:
    """Validate single-use reset token, update password, and revoke active sessions."""
    ip_address = request.client.host if request.client else None
    return await auth_service.reset_password(
        token=payload.token,
        new_password=payload.new_password,
        ip_address=ip_address,
    )


@router.get("/me", response_model=UserProfileResponse)
async def get_current_user_profile(
    principal: AuthPrincipal = Depends(enforce_rate_limit),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> UserProfileResponse:
    """Return authenticated caller profile and role metadata."""
    return await auth_service.get_profile(principal=principal)
