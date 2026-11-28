"""Tests for password reset, 401 error codes, admin RBAC/audit, reconciliation runs, and exports."""

from __future__ import annotations

import csv
import io
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fakeredis.aioredis
import jwt
import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from ai_engine import cross_verifier
from alembic import command
from app.api.dependencies import get_dispatcher, get_password_reset_notifier
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client
from app.db.base import Base
from app.db.models import (
    AuditLog,
    PasswordResetToken,
    ReconciliationRun,
    ReconciliationRunStatus,
    SecurityAuditLog,
    UserRole,
    UserSession,
)
from app.db.session import create_async_engine_from_url, create_session_factory
from app.main import create_app
from app.scripts.bootstrap_admin import bootstrap_admin_user
from app.services.auth_service import AuthService
from app.services.export_service import sanitize_csv_cell
from app.services.llm_clients import DeterministicHashEmbeddingClient
from app.services.review_service import ReconciliationService
from app.workers.tasks import execute_document_job_async
from tests.conftest import FakeJobDispatcher, MockInvoiceLLMClient, make_digital_pdf_bytes

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _CapturingResetNotifier:
    """In-memory test notifier capturing issued reset tokens without leaking in HTTP responses."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_password_reset(
        self,
        *,
        email: str,
        reset_token: str,
        expires_in_minutes: int,
    ) -> None:
        """Record dispatched password reset token for test assertions."""
        self.sent.append(
            {
                "email": email,
                "reset_token": reset_token,
                "expires_in_minutes": expires_in_minutes,
            }
        )


def _secured_settings(base: Settings) -> Settings:
    """Build auth-enabled Settings for security, admin, and export tests."""
    return base.model_copy(
        update={
            "auth_enabled": True,
            "api_key": "test-admin-reset-api-key-1234",
            "jwt_secret_key": "test-admin-reset-jwt-secret-32-bytes!",
            "jwt_algorithm": "HS256",
            "jwt_access_token_expire_minutes": 15,
            "jwt_refresh_token_expire_days": 7,
            "password_reset_expire_minutes": 15,
            "password_reset_expose_dev_token": False,
            "rate_limit_enabled": False,
        }
    )


async def _login(client: AsyncClient, email: str, password: str) -> dict[str, Any]:
    """Authenticate via /api/v1/auth/login and return parsed JSON token payload."""
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return dict(resp.json())


def test_alembic_0006_upgrade_downgrade_and_pg_ddl(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify migration 0006 tables cleanly upgrade/downgrade on SQLite and emit Postgres DDL."""
    db_path = tmp_path / f"mig_0006_{uuid.uuid4().hex[:8]}.db"
    cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")

    script_dir = ScriptDirectory.from_config(cfg)
    for rev in script_dir.walk_revisions():
        assert len(rev.revision) <= 32

    command.upgrade(cfg, "head")
    sync_engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        tables = set(sa.inspect(sync_engine).get_table_names())
        assert {"password_reset_tokens", "security_audit_logs", "reconciliation_runs"} <= tables

        command.downgrade(cfg, "0005_user_registration_fields")
        down_tables = set(sa.inspect(sync_engine).get_table_names())
        assert "password_reset_tokens" not in down_tables
        assert "security_audit_logs" not in down_tables
        assert "reconciliation_runs" not in down_tables

        command.upgrade(cfg, "head")
        up_tables = set(sa.inspect(sync_engine).get_table_names())
        assert {"password_reset_tokens", "security_audit_logs", "reconciliation_runs"} <= up_tables
    finally:
        sync_engine.dispose()

    pg_cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    pg_cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    pg_cfg.set_main_option(
        "sqlalchemy.url",
        "postgresql+asyncpg://postgres:postgres@localhost:5432/doc_intelligence",
    )
    capsys.readouterr()
    command.upgrade(pg_cfg, "head", sql=True)
    ddl = capsys.readouterr().out
    assert "CREATE TABLE password_reset_tokens" in ddl
    assert "CREATE TABLE security_audit_logs" in ddl
    assert "CREATE TABLE reconciliation_runs" in ddl


def test_postman_collection_is_valid_json_and_includes_new_endpoints() -> None:
    """Verify updated postman_collection.json parses cleanly and covers all new routes."""
    collection_path = _PROJECT_ROOT / "postman_collection.json"
    data = json.loads(collection_path.read_text(encoding="utf-8"))
    raw_paths: list[str] = []

    def _collect(items: list[dict[str, Any]]) -> None:
        for item in items:
            if "item" in item:
                _collect(item["item"])
            req = item.get("request")
            if req and isinstance(req.get("url"), dict):
                raw_paths.append(str(req["url"].get("raw", "")))

    _collect(data["item"])
    joined = "\n".join(raw_paths)
    for expected in (
        "/api/v1/auth/forgot-password",
        "/api/v1/auth/reset-password",
        "/api/v1/admin/users",
        "/api/v1/admin/users/:user_id/role",
        "/api/v1/admin/users/:user_id/status",
        "/api/v1/admin/audit-logs",
        "/api/v1/reconciliation/runs",
        "/api/v1/reconciliation/runs/:run_id",
        "/api/v1/reconciliation/export",
        "/api/v1/extractions/export",
        "/api/v1/documents/:document_id/audit-logs/export",
    ):
        assert expected in joined


async def test_token_expiry_invalid_revoked_error_codes_and_password_reset_flow(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Test consistent 401 error_codes and complete single-use password reset lifecycle."""
    cfg = _secured_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    notifier = _CapturingResetNotifier()
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = FakeJobDispatcher
    app.dependency_overrides[get_password_reset_notifier] = lambda: notifier

    async with session_factory() as session:
        auth = AuthService(session=session, settings=cfg, redis=redis_client)
        user = await auth.create_user(
            email="reset.user@example.com",
            password="InitialPassword1",
            full_name="Reset Candidate",
            role=UserRole.OPERATOR,
        )

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            # Missing credentials -> 401 AUTHENTICATION_REQUIRED
            no_auth = await client.get("/api/v1/auth/me")
            assert no_auth.status_code == 401
            assert no_auth.json()["error_code"] == "AUTHENTICATION_REQUIRED"

            # Malformed Bearer JWT -> 401 TOKEN_INVALID
            bad_jwt = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": "Bearer not.a.jwt"},
            )
            assert bad_jwt.status_code == 401
            assert bad_jwt.json()["error_code"] == "TOKEN_INVALID"

            # Expired access JWT -> 401 TOKEN_EXPIRED
            expired_access = jwt.encode(
                {
                    "sub": str(user.id),
                    "role": user.role,
                    "sid": str(uuid.uuid4()),
                    "jti": "expired-jti",
                    "type": "access",
                    "exp": int(time.time()) - 30,
                },
                cfg.jwt_secret_key,
                algorithm=cfg.jwt_algorithm,
            )
            exp_resp = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {expired_access}"},
            )
            assert exp_resp.status_code == 401
            assert exp_resp.json()["error_code"] == "TOKEN_EXPIRED"

            # Expired refresh JWT -> 401 TOKEN_EXPIRED; invalid refresh -> 401 TOKEN_INVALID
            expired_refresh = jwt.encode(
                {
                    "sub": str(user.id),
                    "sid": str(uuid.uuid4()),
                    "jti": "expired-ref-jti",
                    "type": "refresh",
                    "exp": int(time.time()) - 30,
                },
                cfg.jwt_secret_key,
                algorithm=cfg.jwt_algorithm,
            )
            exp_ref_resp = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": expired_refresh},
            )
            assert exp_ref_resp.status_code == 401
            assert exp_ref_resp.json()["error_code"] == "TOKEN_EXPIRED"

            bad_ref_resp = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": "totally-invalid-refresh-token-value"},
            )
            assert bad_ref_resp.status_code == 401
            assert bad_ref_resp.json()["error_code"] == "TOKEN_INVALID"

            # Login two active sessions BEFORE password reset
            sess1 = await _login(client, "reset.user@example.com", "InitialPassword1")
            sess2 = await _login(client, "reset.user@example.com", "InitialPassword1")
            assert (
                await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {sess1['access_token']}"},
                )
            ).status_code == 200

            # Expired DB session family -> 401 TOKEN_EXPIRED
            async with session_factory() as session:
                await session.execute(
                    update(UserSession)
                    .where(UserSession.token_family_id == uuid.UUID(sess2["session_id"]))
                    .values(expires_at=datetime.now(UTC) - timedelta(minutes=5))
                )
                await session.commit()

            exp_sess_resp = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {sess2['access_token']}"},
            )
            assert exp_sess_resp.status_code == 401
            assert exp_sess_resp.json()["error_code"] == "TOKEN_EXPIRED"

            # Forgot-password must be strictly non-enumerating between known and unknown emails
            unknown_forgot = await client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "nobody.here@example.com"},
            )
            known_forgot = await client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "Reset.User@Example.com"},
            )
            assert unknown_forgot.status_code == 200
            assert known_forgot.status_code == 200
            assert unknown_forgot.json() == known_forgot.json()
            assert known_forgot.json()["debug_reset_token"] is None
            assert len(notifier.sent) == 1
            raw_token_1 = str(notifier.sent[0]["reset_token"])

            # Verify hashed token persisted (plaintext is NOT stored)
            async with session_factory() as session:
                rows = list(
                    (
                        await session.execute(
                            select(PasswordResetToken).where(PasswordResetToken.user_id == user.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(rows) == 1
                assert rows[0].token_hash != raw_token_1

            # Requesting a second token invalidates the first one
            await client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "reset.user@example.com"},
            )
            assert len(notifier.sent) == 2
            raw_token_2 = str(notifier.sent[1]["reset_token"])

            stale_reset = await client.post(
                "/api/v1/auth/reset-password",
                json={"token": raw_token_1, "new_password": "UpdatedPassword1"},
            )
            assert stale_reset.status_code == 400
            assert stale_reset.json()["error_code"] == "RESET_TOKEN_INVALID"

            # Force expiry on second token and confirm RESET_TOKEN_EXPIRED
            async with session_factory() as session:
                await session.execute(
                    update(PasswordResetToken)
                    .where(
                        PasswordResetToken.user_id == user.id,
                        PasswordResetToken.invalidated_at.is_(None),
                    )
                    .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
                )
                await session.commit()

            expired_reset = await client.post(
                "/api/v1/auth/reset-password",
                json={"token": raw_token_2, "new_password": "UpdatedPassword1"},
            )
            assert expired_reset.status_code == 400
            assert expired_reset.json()["error_code"] == "RESET_TOKEN_EXPIRED"

            # Issue fresh valid token -> reset password -> revokes existing sessions
            await client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "reset.user@example.com"},
            )
            raw_token_3 = str(notifier.sent[2]["reset_token"])
            reset_ok = await client.post(
                "/api/v1/auth/reset-password",
                json={"token": raw_token_3, "new_password": "BrandNewPassword9"},
            )
            assert reset_ok.status_code == 200
            assert reset_ok.json()["reset"] is True
            assert reset_ok.json()["sessions_revoked"] >= 1

            # Reusing single-use token must fail with RESET_TOKEN_INVALID
            replay_reset = await client.post(
                "/api/v1/auth/reset-password",
                json={"token": raw_token_3, "new_password": "AnotherPassword9"},
            )
            assert replay_reset.status_code == 400
            assert replay_reset.json()["error_code"] == "RESET_TOKEN_INVALID"

            # Prior session access & refresh tokens are now revoked (TOKEN_REVOKED)
            old_me = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {sess1['access_token']}"},
            )
            assert old_me.status_code == 401
            assert old_me.json()["error_code"] == "TOKEN_REVOKED"

            old_refresh = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": sess1["refresh_token"]},
            )
            assert old_refresh.status_code == 401
            assert old_refresh.json()["error_code"] == "TOKEN_REVOKED"

            # Old password rejected, new password succeeds
            old_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "reset.user@example.com", "password": "InitialPassword1"},
            )
            assert old_login.status_code == 401
            assert old_login.json()["error_code"] == "INVALID_CREDENTIALS"

            new_login = await _login(client, "reset.user@example.com", "BrandNewPassword9")
            assert new_login["user"]["email"] == "reset.user@example.com"
    finally:
        await close_redis_client(redis_client)


async def test_admin_user_role_status_tenant_isolation_and_audit_logs(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify admin-only RBAC, tenant isolation, self-lockout guards, and immutable audit logs."""
    cfg = _secured_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = FakeJobDispatcher

    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()

    async with session_factory() as session:
        auth = AuthService(session=session, settings=cfg, redis=redis_client)
        admin_a = await auth.create_user(
            email="admin_a@example.com",
            password="Password!123",
            role=UserRole.ADMIN,
            tenant_id=tenant_a,
        )
        op_a = await auth.create_user(
            email="op_a@example.com",
            password="Password!123",
            full_name="Tenant A Operator",
            role=UserRole.OPERATOR,
            tenant_id=tenant_a,
        )
        await auth.create_user(
            email="rev_a@example.com",
            password="Password!123",
            role=UserRole.REVIEWER,
            tenant_id=tenant_a,
        )
        op_b = await auth.create_user(
            email="op_b@example.com",
            password="Password!123",
            full_name="Tenant B Operator",
            role=UserRole.OPERATOR,
            tenant_id=tenant_b,
        )

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            admin_login = await _login(client, "admin_a@example.com", "Password!123")
            admin_tok = admin_login["access_token"]
            rev_tok = (await _login(client, "rev_a@example.com", "Password!123"))["access_token"]
            op_a_login = await _login(client, "op_a@example.com", "Password!123")
            op_a_tok = op_a_login["access_token"]

            admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
            rev_hdr = {"Authorization": f"Bearer {rev_tok}"}
            op_hdr = {"Authorization": f"Bearer {op_a_tok}"}

            # Non-admins (operator, reviewer) receive 403 on all /admin endpoints
            for hdr in (op_hdr, rev_hdr):
                assert (await client.get("/api/v1/admin/users", headers=hdr)).status_code == 403
                assert (
                    await client.patch(
                        f"/api/v1/admin/users/{op_a.id}/role",
                        headers=hdr,
                        json={"role": "reviewer"},
                    )
                ).status_code == 403
                assert (
                    await client.patch(
                        f"/api/v1/admin/users/{op_a.id}/status",
                        headers=hdr,
                        json={"is_active": False},
                    )
                ).status_code == 403
                assert (
                    await client.get("/api/v1/admin/audit-logs", headers=hdr)
                ).status_code == 403

            # Tenant A admin sees only Tenant A users, never Tenant B users
            list_resp = await client.get("/api/v1/admin/users", headers=admin_hdr)
            assert list_resp.status_code == 200
            listed_emails = {u["email"] for u in list_resp.json()["items"]}
            assert listed_emails == {"admin_a@example.com", "op_a@example.com", "rev_a@example.com"}
            assert "op_b@example.com" not in listed_emails

            # Cross-tenant user inspection / mutation -> 404 or 403
            assert (
                await client.get(f"/api/v1/admin/users/{op_b.id}", headers=admin_hdr)
            ).status_code == 404
            assert (
                await client.patch(
                    f"/api/v1/admin/users/{op_b.id}/role",
                    headers=admin_hdr,
                    json={"role": "reviewer"},
                )
            ).status_code == 404
            assert (
                await client.get(
                    f"/api/v1/admin/users?tenant_id={tenant_b}",
                    headers=admin_hdr,
                )
            ).status_code == 403

            # Self-demotion & self-deactivation blocked cleanly
            self_demote = await client.patch(
                f"/api/v1/admin/users/{admin_a.id}/role",
                headers=admin_hdr,
                json={"role": "viewer"},
            )
            assert self_demote.status_code == 400
            assert self_demote.json()["error_code"] == "SELF_DEMOTION_FORBIDDEN"

            self_deactivate = await client.patch(
                f"/api/v1/admin/users/{admin_a.id}/status",
                headers=admin_hdr,
                json={"is_active": False},
            )
            assert self_deactivate.status_code == 400
            assert self_deactivate.json()["error_code"] == "SELF_DEACTIVATION_FORBIDDEN"

            # Valid role promotion works immediately and writes immutable SecurityAuditLog
            role_up = await client.patch(
                f"/api/v1/admin/users/{op_a.id}/role",
                headers=admin_hdr,
                json={"role": "reviewer", "reason": "Audit promotion"},
            )
            assert role_up.status_code == 200
            assert role_up.json()["role"] == "reviewer"

            # Deactivating op_a immediately revokes existing session & records audit entry
            status_down = await client.patch(
                f"/api/v1/admin/users/{op_a.id}/status",
                headers=admin_hdr,
                json={"is_active": False, "reason": "Offboarding"},
            )
            assert status_down.status_code == 200
            assert status_down.json()["is_active"] is False

            revoked_call = await client.get("/api/v1/auth/me", headers=op_hdr)
            assert revoked_call.status_code == 401
            assert revoked_call.json()["error_code"] == "TOKEN_REVOKED"

            audit_resp = await client.get("/api/v1/admin/audit-logs", headers=admin_hdr)
            assert audit_resp.status_code == 200
            actions = [row["action"] for row in audit_resp.json()["items"]]
            assert "admin.user_role_updated" in actions
            assert "admin.user_status_updated" in actions
    finally:
        await close_redis_client(redis_client)


async def test_bootstrap_admin_cli_helper_creates_and_promotes_idempotently(
    tmp_path: Path,
) -> None:
    """Verify bootstrap_admin_user initializes DB admin and promotes existing operators."""
    db_path = tmp_path / "bootstrap.db"
    cfg = Settings(
        environment="test",
        database_url_override=f"sqlite+aiosqlite:///{db_path}",
    )
    engine = create_async_engine_from_url(cfg.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            op = await AuthService(session=session, settings=cfg).create_user(
                email="promote.me@example.com",
                password="Password123",
                role=UserRole.OPERATOR,
            )

        outcome1, admin_id = await bootstrap_admin_user(
            email="boot.admin@example.com",
            password="AdminPassword123",
            full_name="Bootstrap Admin",
            settings=cfg,
        )
        assert outcome1 == "created"

        outcome_idem, same_id = await bootstrap_admin_user(
            email="boot.admin@example.com",
            password="AdminPassword123",
            settings=cfg,
        )
        assert outcome_idem == "already_admin"
        assert same_id == admin_id

        outcome_prom, prom_id = await bootstrap_admin_user(
            email="promote.me@example.com",
            promote_existing=True,
            settings=cfg,
        )
        assert outcome_prom == "promoted"
        assert prom_id == op.id

        async with factory() as session:
            logs = list((await session.execute(select(SecurityAuditLog))).scalars().all())
            actions = {entry.action for entry in logs}
            assert {"bootstrap.admin_created", "bootstrap.admin_promoted"} <= actions
    finally:
        await engine.dispose()


async def test_reconciliation_run_persistence_partial_failed_and_exports(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify ReconciliationRun history (completed/partial/failed) and CSV/JSON/Markdown exports."""
    assert sanitize_csv_cell("=CMD|'/C calc'!A0") == "'=CMD|'/C calc'!A0"
    assert sanitize_csv_cell("+1+1") == "'+1+1"
    assert sanitize_csv_cell("-2+3") == "'-2+3"
    assert sanitize_csv_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert sanitize_csv_cell("  =HYPERLINK()") == "'  =HYPERLINK()"
    assert sanitize_csv_cell("Normal Supplier") == "Normal Supplier"

    cfg = _secured_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = FakeJobDispatcher

    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()

    async with session_factory() as session:
        auth = AuthService(session=session, settings=cfg, redis=redis_client)
        rev_a = await auth.create_user(
            email="rev_exp_a@example.com",
            password="Password!123",
            role=UserRole.REVIEWER,
            tenant_id=tenant_a,
        )
        await auth.create_user(
            email="op_exp_a@example.com",
            password="Password!123",
            role=UserRole.OPERATOR,
            tenant_id=tenant_a,
        )
        await auth.create_user(
            email="rev_exp_b@example.com",
            password="Password!123",
            role=UserRole.REVIEWER,
            tenant_id=tenant_b,
        )

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            rev_a_tok = (await _login(client, "rev_exp_a@example.com", "Password!123"))[
                "access_token"
            ]
            op_a_tok = (await _login(client, "op_exp_a@example.com", "Password!123"))[
                "access_token"
            ]
            rev_b_tok = (await _login(client, "rev_exp_b@example.com", "Password!123"))[
                "access_token"
            ]
            rev_a_hdr = {"Authorization": f"Bearer {rev_a_tok}"}
            op_a_hdr = {"Authorization": f"Bearer {op_a_tok}"}
            rev_b_hdr = {"Authorization": f"Bearer {rev_b_tok}"}

            # Seed Tenant A docs: completed PDF, CSV, queued PDF, and formula payload
            pdf_bytes = make_digital_pdf_bytes(
                "INVOICE INV-2026-1002\nDate: 2026-11-18\n"
                "Supplier: =CMD|'calc'\nTotal: 580.00"
            )
            csv_bytes = (
                b"invoice_number;invoice_date;supplier_name;tax;total\n"
                b"INV-2026-1002;2026-11-18;Delta Office Supplies Co.;50.00;550.00\n"
            )
            queued_pdf_bytes = make_digital_pdf_bytes("INVOICE INV-QUEUED-1 100.00")

            up_pdf = await client.post(
                "/api/v1/documents/upload",
                headers=rev_a_hdr,
                files={"files": ("inv_a.pdf", pdf_bytes, "application/pdf")},
            )
            up_csv = await client.post(
                "/api/v1/documents/upload",
                headers=rev_a_hdr,
                files={"files": ("ledger_a.csv", csv_bytes, "text/csv")},
            )
            up_queued = await client.post(
                "/api/v1/documents/upload",
                headers=rev_a_hdr,
                files={"files": ("queued_a.pdf", queued_pdf_bytes, "application/pdf")},
            )
            doc_pdf_id = uuid.UUID(up_pdf.json()[0]["document_id"])
            doc_csv_id = uuid.UUID(up_csv.json()[0]["document_id"])
            doc_queued_id = uuid.UUID(up_queued.json()[0]["document_id"])

            await execute_document_job_async(
                document_id=doc_pdf_id,
                job_id=uuid.UUID(up_pdf.json()[0]["job_id"]),
                session_factory=session_factory,
                redis=redis_client,
                settings=cfg,
                llm_client=MockInvoiceLLMClient(
                    payload={
                        "invoice_number": "INV-2026-1002",
                        "invoice_date": "2026-11-18",
                        "supplier_name": "=CMD|'calc'",
                        "customer_name": "+MaliciousFormula",
                        "currency": "USD",
                        "subtotal": "500.00",
                        "tax": "50.00",
                        "total": "580.00",
                        "line_items": [],
                        "uncertain_fields": [],
                    }
                ),
                embedding_provider=DeterministicHashEmbeddingClient(768),
            )
            await execute_document_job_async(
                document_id=doc_csv_id,
                job_id=uuid.UUID(up_csv.json()[0]["job_id"]),
                session_factory=session_factory,
                redis=redis_client,
                settings=cfg,
                llm_client=MockInvoiceLLMClient(),
                embedding_provider=DeterministicHashEmbeddingClient(768),
            )

            # Complete run across completed documents
            run_ok = await client.post(
                "/api/v1/reconciliation/run",
                headers=rev_a_hdr,
                json={
                    "document_ids": [str(doc_pdf_id), str(doc_csv_id)],
                    "include_pdf_to_pdf": False,
                    "include_pdf_to_spreadsheet": True,
                },
            )
            assert run_ok.status_code == 200
            run_ok_body = run_ok.json()
            assert run_ok_body["status"] == "completed"
            assert run_ok_body["total_checked"] == 1
            assert run_ok_body["mismatch_count"] == 1
            assert run_ok_body["needs_review_count"] == 1
            run1_id = run_ok_body["run_id"]
            recon_rec_id = run_ok_body["items"][0]["id"]

            # Partial run when requested documents include a non-completed document
            run_partial = await client.post(
                "/api/v1/reconciliation/run",
                headers=rev_a_hdr,
                json={
                    "document_ids": [str(doc_pdf_id), str(doc_csv_id), str(doc_queued_id)],
                    "include_pdf_to_pdf": False,
                    "include_pdf_to_spreadsheet": True,
                },
            )
            assert run_partial.status_code == 200
            partial_body = run_partial.json()
            assert partial_body["status"] == "partial"
            assert str(doc_queued_id) in str(partial_body["error_summary"])

            # List & get run metadata (and verify cross-tenant reviewer cannot see Tenant A run)
            runs_list = await client.get("/api/v1/reconciliation/runs", headers=rev_a_hdr)
            assert runs_list.status_code == 200
            assert runs_list.json()["total"] == 2

            run_detail = await client.get(
                f"/api/v1/reconciliation/runs/{run1_id}",
                headers=rev_a_hdr,
            )
            assert run_detail.status_code == 200
            assert run_detail.json()["status"] == "completed"
            assert len(run_detail.json()["items"]) == 1

            assert (
                await client.get(f"/api/v1/reconciliation/runs/{run1_id}", headers=rev_b_hdr)
            ).status_code == 404
            assert (
                await client.get(f"/api/v1/reconciliation/runs/{run1_id}", headers=op_a_hdr)
            ).status_code == 403

            # Reviewing an item syncs needs_review_count on parent ReconciliationRun
            resolve_resp = await client.patch(
                f"/api/v1/reconciliation/{recon_rec_id}/resolve",
                headers=rev_a_hdr,
                json={"needs_manual_review": False, "resolution_note": "@Verified-Note"},
            )
            assert resolve_resp.status_code == 200
            refreshed_run = await client.get(
                f"/api/v1/reconciliation/runs/{run1_id}",
                headers=rev_a_hdr,
            )
            assert refreshed_run.json()["needs_review_count"] == 0

            # Verify FAILED run metadata persisted if verifier raises mid-run
            async with session_factory() as session:
                svc = ReconciliationService(session=session, redis=redis_client)

                def _boom(*args: Any, **kwargs: Any) -> Any:
                    raise RuntimeError(
                        "Synthetic CrossVerifier outage token=AIzaSySecret1234567890abcd"
                    )

                orig = cross_verifier.CrossVerifier.verify_pdf_to_spreadsheets
                cross_verifier.CrossVerifier.verify_pdf_to_spreadsheets = _boom  # type: ignore[method-assign]
                try:
                    with pytest.raises(RuntimeError):
                        await svc.run_reconciliation(
                            document_ids=[doc_pdf_id, doc_csv_id],
                            include_pdf_to_pdf=False,
                            include_pdf_to_spreadsheet=True,
                            actor=str(rev_a.id),
                        )
                finally:
                    cross_verifier.CrossVerifier.verify_pdf_to_spreadsheets = orig  # type: ignore[method-assign]

            failed_runs = await client.get(
                f"/api/v1/reconciliation/runs?status={ReconciliationRunStatus.FAILED.value}",
                headers=rev_a_hdr,
            )
            async with session_factory() as session:
                failed_db = list(
                    (
                        await session.execute(
                            select(ReconciliationRun).where(
                                ReconciliationRun.status == ReconciliationRunStatus.FAILED.value
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(failed_db) == 1
                assert failed_db[0].error_summary is not None
                assert "AIzaSySecret" not in failed_db[0].error_summary
                audits = list(
                    (
                        await session.execute(
                            select(AuditLog).where(AuditLog.document_id == doc_pdf_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(audits) >= 1

            assert failed_runs.status_code == 200

            # Export RBAC check: operator -> 403
            for ep in (
                "/api/v1/extractions/export?format=csv",
                "/api/v1/reconciliation/export?format=csv",
                f"/api/v1/documents/{doc_pdf_id}/audit-logs/export?format=json",
            ):
                assert (await client.get(ep, headers=op_a_hdr)).status_code == 403

            # Export extractions CSV with formula-injection neutralization
            ext_csv = await client.get(
                "/api/v1/extractions/export?format=csv",
                headers=rev_a_hdr,
            )
            assert ext_csv.status_code == 200
            assert "attachment; filename=\"extractions_export.csv\"" in ext_csv.headers[
                "content-disposition"
            ]
            parsed_csv = list(csv.DictReader(io.StringIO(ext_csv.text)))
            malicious_rows = [r for r in parsed_csv if r["document_id"] == str(doc_pdf_id)]
            assert len(malicious_rows) == 1
            assert malicious_rows[0]["supplier_name"] == "'=CMD|'calc'"
            assert malicious_rows[0]["customer_name"] == "'+MaliciousFormula"

            # Export extractions JSON scoped: tenant B sees 0 tenant A items
            ext_json_b = await client.get(
                "/api/v1/extractions/export?format=json",
                headers=rev_b_hdr,
            )
            assert ext_json_b.status_code == 200
            assert ext_json_b.json()["total_records"] == 0

            # Export reconciliation CSV (also neutralizes '@Verified-Note') and JSON
            rec_csv = await client.get(
                f"/api/v1/reconciliation/export?format=csv&run_id={run1_id}",
                headers=rev_a_hdr,
            )
            assert rec_csv.status_code == 200
            assert "attachment;" in rec_csv.headers["content-disposition"]
            rec_rows = list(csv.DictReader(io.StringIO(rec_csv.text)))
            assert len(rec_rows) == 1
            assert rec_rows[0]["resolution_note"] == "'@Verified-Note"

            rec_json = await client.get(
                f"/api/v1/reconciliation/export?format=json&run_id={run1_id}",
                headers=rev_a_hdr,
            )
            assert rec_json.status_code == 200
            assert rec_json.json()["total_records"] == 1

            # Audit log exports: JSON report, Markdown report, CSV
            audit_json = await client.get(
                f"/api/v1/documents/{doc_pdf_id}/audit-logs/export?format=json",
                headers=rev_a_hdr,
            )
            assert audit_json.status_code == 200
            assert "audit_report.json" in audit_json.headers["content-disposition"]
            report = audit_json.json()
            assert report["report_type"] == "document_audit_report"
            assert report["summary"]["audit_event_count"] >= 2

            audit_md = await client.get(
                f"/api/v1/documents/{doc_pdf_id}/audit-logs/export?format=markdown",
                headers=rev_a_hdr,
            )
            assert audit_md.status_code == 200
            assert "audit_report.md" in audit_md.headers["content-disposition"]
            assert "# Document Audit Report" in audit_md.text
            assert "## Audit Timeline" in audit_md.text

            audit_csv = await client.get(
                f"/api/v1/documents/{doc_pdf_id}/audit-logs/export?format=csv",
                headers=rev_a_hdr,
            )
            assert audit_csv.status_code == 200
            assert "audit_logs.csv" in audit_csv.headers["content-disposition"]

            # Cross-tenant audit export blocked with 404
            assert (
                await client.get(
                    f"/api/v1/documents/{doc_pdf_id}/audit-logs/export?format=json",
                    headers=rev_b_hdr,
                )
            ).status_code == 404
    finally:
        await close_redis_client(redis_client)
