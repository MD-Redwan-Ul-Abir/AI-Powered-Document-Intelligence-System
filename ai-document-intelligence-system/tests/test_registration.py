"""Tests for user registration API, HTML registration page, RBAC defaults, and migration."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import fakeredis.aioredis
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import ASGITransport, AsyncClient

from alembic import command
from app.api.dependencies import get_dispatcher
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client
from app.main import create_app
from tests.conftest import FakeJobDispatcher, make_digital_pdf_bytes

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def _auth_enabled_settings(base: Settings) -> Settings:
    """Create Settings with JWT auth enabled."""
    return base.model_copy(
        update={
            "auth_enabled": True,
            "api_key": "reg-service-api-key-1234",
            "jwt_secret_key": "registration-jwt-signing-secret-32b!",
            "jwt_algorithm": "HS256",
            "jwt_access_token_expire_minutes": 15,
            "jwt_refresh_token_expire_days": 7,
            "rate_limit_enabled": False,
        }
    )


async def test_register_endpoint_creates_user_issues_tokens_and_isolates_scope(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify POST /api/v1/auth/register creates an operator account with registration_id."""
    cfg = _auth_enabled_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = FakeJobDispatcher

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            reg_resp = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Redwan Abir",
                    "email": "Redwan.User@Example.com",
                    "phone_number": "+880 1711-000001",
                    "password": "Password123",
                },
            )
            assert reg_resp.status_code == 201
            payload: dict[str, Any] = reg_resp.json()
            assert payload["access_token"]
            assert payload["refresh_token"]
            user = payload["user"]
            assert user["email"] == "redwan.user@example.com"
            assert user["phone_number"] == "+8801711000001"
            assert user["full_name"] == "Redwan Abir"
            assert user["role"] == "operator"
            assert user["is_active"] is True
            assert user["is_email_verified"] is False
            assert user["registration_id"].startswith("REG-")

            auth_headers = {"Authorization": f"Bearer {payload['access_token']}"}
            me_resp = await client.get("/api/v1/auth/me", headers=auth_headers)
            assert me_resp.status_code == 200
            assert me_resp.json()["registration_id"] == user["registration_id"]
            assert me_resp.json()["phone_number"] == "+8801711000001"

            pdf = make_digital_pdf_bytes("Reg user invoice INV-REG-1 10.00")
            upload_resp = await client.post(
                "/api/v1/documents/upload",
                headers=auth_headers,
                files={"files": ("reg_doc.pdf", pdf, "application/pdf")},
            )
            assert upload_resp.status_code == 202

            # Operator cannot call reviewer-only metrics endpoint (no privilege escalation)
            metrics_resp = await client.get("/api/v1/metrics/summary", headers=auth_headers)
            assert metrics_resp.status_code == 403

            # Duplicate email -> 409
            dup_email = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Another Name",
                    "email": "redwan.user@example.com",
                    "phone_number": "+8801711000099",
                    "password": "Password123",
                },
            )
            assert dup_email.status_code == 409
            assert dup_email.json()["error_code"] == "DUPLICATE_RECORD"

            # Duplicate normalized phone -> 409
            dup_phone = await client.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Another Name",
                    "email": "second@example.com",
                    "phone_number": "+8801711000001",
                    "password": "Password123",
                },
            )
            assert dup_phone.status_code == 409
            assert dup_phone.json()["error_code"] == "DUPLICATE_RECORD"

            # Login with the newly registered account works
            login_resp = await client.post(
                "/api/v1/auth/login",
                json={"email": "redwan.user@example.com", "password": "Password123"},
            )
            assert login_resp.status_code == 200
            assert login_resp.json()["user"]["registration_id"] == user["registration_id"]
    finally:
        await close_redis_client(redis_client)


async def test_register_validation_rejects_bad_inputs_and_role_override(
    api_client: AsyncClient,
) -> None:
    """Verify invalid phone/password/email or extra role field returns HTTP 422."""
    bad_role = await api_client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test User",
            "email": "valid@example.com",
            "phone_number": "+8801711000002",
            "password": "Password123",
            "role": "admin",
        },
    )
    assert bad_role.status_code == 422

    bad_phone = await api_client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test User",
            "email": "valid2@example.com",
            "phone_number": "123",
            "password": "Password123",
        },
    )
    assert bad_phone.status_code == 422

    weak_pw = await api_client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Test User",
            "email": "valid3@example.com",
            "phone_number": "+8801711000003",
            "password": "onlyletters",
        },
    )
    assert weak_pw.status_code == 422


async def test_registration_html_pages_served_with_accessible_signup_markup(
    api_client: AsyncClient,
) -> None:
    """Verify GET /register and GET /api/v1/auth/register return the registration page."""
    for path in ("/register", "/api/v1/auth/register"):
        resp = await api_client.get(path)
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "")
        html = resp.text
        assert '<form id="register-form"' in html
        assert 'autocomplete="name"' in html
        assert 'autocomplete="username"' in html
        assert 'autocomplete="tel"' in html
        assert 'autocomplete="new-password"' in html
        assert "Registration ID" in html
        assert ":user-invalid" in html


async def test_auth_me_honors_bearer_token_even_when_auth_disabled(
    api_client: AsyncClient,
) -> None:
    """Verify supplied Bearer tokens authenticate the real user even when AUTH_ENABLED=false."""
    anon_me = await api_client.get("/api/v1/auth/me")
    assert anon_me.status_code == 200
    assert anon_me.json()["subject"] == "anonymous"
    assert anon_me.json()["auth_method"] == "disabled"

    # Empty Bearer header still falls back to anonymous when AUTH_ENABLED=false
    empty_bearer_me = await api_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer   "},
    )
    assert empty_bearer_me.status_code == 200
    assert empty_bearer_me.json()["subject"] == "anonymous"

    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Dev Token User",
            "email": "devtoken@example.com",
            "phone_number": "+8801711000055",
            "password": "Password123",
        },
    )
    assert reg.status_code == 201
    token = reg.json()["access_token"]
    reg_id = reg.json()["user"]["registration_id"]

    authed_me = await api_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert authed_me.status_code == 200
    me_body = authed_me.json()
    assert me_body["email"] == "devtoken@example.com"
    assert me_body["phone_number"] == "+8801711000055"
    assert me_body["full_name"] == "Dev Token User"
    assert me_body["registration_id"] == reg_id
    assert me_body["role"] == "operator"
    assert me_body["auth_method"] == "jwt"

    bad_bearer = await api_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer invalid.jwt.token"},
    )
    assert bad_bearer.status_code == 401


def test_alembic_0005_upgrade_downgrade_and_pg_ddl(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify migration 0005 user registration columns on SQLite and Postgres offline SQL."""
    db_path = tmp_path / f"mig_0005_{uuid.uuid4().hex[:8]}.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")

    script_dir = ScriptDirectory.from_config(cfg)
    for rev in script_dir.walk_revisions():
        assert len(rev.revision) <= 32

    command.upgrade(cfg, "head")
    sync_engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        cols = {col["name"] for col in sa.inspect(sync_engine).get_columns("users")}
        assert {"registration_id", "phone_number", "is_email_verified", "email_verified_at"} <= cols
    finally:
        sync_engine.dispose()

    command.downgrade(cfg, "0004_missing_and_trgm_indexes")
    command.upgrade(cfg, "head")

    pg_cfg = Config("alembic.ini")
    pg_cfg.set_main_option(
        "sqlalchemy.url",
        "postgresql+asyncpg://postgres:postgres@localhost:5432/doc_intelligence",
    )
    capsys.readouterr()
    command.upgrade(pg_cfg, "head", sql=True)
    ddl = capsys.readouterr().out
    assert "ADD COLUMN registration_id" in ddl
    assert "ADD COLUMN phone_number" in ddl
    assert "ix_users_registration_id" in ddl
    assert "ix_users_phone_number" in ddl
